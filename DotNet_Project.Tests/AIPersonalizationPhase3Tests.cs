using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services;

namespace DotNet_Project.Tests;

public class AIPersonalizationPhase3Tests
{
    [Fact]
    public async Task MemoryService_ExtractsValidatesUpdatesDeletesExpiresAndIsolates()
    {
        var (db, conn, parentA, _, profileA) = await TestDbContextFactory.CreateSeededTestContextAsync();
        using var _ = conn;
        using var __ = db;

        var childBUser = new ApplicationUser { Id = "p3-cb", UserName = "p3_cb@test.com", Email = "p3_cb@test.com", FullName = "Child B" };
        db.Users.Add(childBUser);
        await db.SaveChangesAsync();
        var profileB = new ChildProfile { ChildUserId = childBUser.Id, ParentUserId = parentA.Id, ChildName = "Child B", DateOfBirth = new DateOnly(2015, 2, 2) };
        db.ChildProfiles.Add(profileB);
        await db.SaveChangesAsync();

        var memSvc = new AIMemoryService(db);

        // 1. Extraction stores as Inferred (never Confirmed)
        await memSvc.ExtractAndStoreFromChildTurnAsync(profileA.Id, "conv-1", "I like drawing comics and keep it short please.", new List<ChatMessage>());
        var childAMemories = await memSvc.GetChildMemoriesAsync(profileA.Id);
        Assert.Equal(2, childAMemories.Count);
        Assert.All(childAMemories, m => Assert.Equal(AIMemoryConfidence.Inferred, m.Confidence));

        // 2. Sensitive/clinical/contact candidates are rejected
        Assert.Null(await memSvc.UpsertChildMemoryAsync(profileA.Id, new UpsertMemoryRequest { Category = AIMemoryCategories.Goal, Key = "k1", Value = "Diagnose my anxiety disorder" }));
        Assert.Null(await memSvc.UpsertChildMemoryAsync(profileA.Id, new UpsertMemoryRequest { Category = AIMemoryCategories.Goal, Key = "k2", Value = "Email me at kid@example.com" }));
        Assert.Null(await memSvc.UpsertChildMemoryAsync(profileA.Id, new UpsertMemoryRequest { Category = AIMemoryCategories.Goal, Key = "k3", Value = "I want to hurt myself" }));

        // 3. Cross-child isolation on read, update, delete
        Assert.Empty(await memSvc.GetChildMemoriesAsync(profileB.Id));
        var firstMem = childAMemories[0];
        Assert.Null(await memSvc.UpdateChildMemoryAsync(profileB.Id, firstMem.Id, "Tampered"));
        Assert.False(await memSvc.DeleteChildMemoryAsync(profileB.Id, firstMem.Id));

        // 4. Owner update promotes to Confirmed; owner delete removes
        var updated = await memSvc.UpdateChildMemoryAsync(profileA.Id, firstMem.Id, "Drawing nature comics");
        Assert.NotNull(updated);
        Assert.Equal(AIMemoryConfidence.Confirmed, updated!.Confidence);
        Assert.True(await memSvc.DeleteChildMemoryAsync(profileA.Id, firstMem.Id));

        // 5. Expired memory is excluded
        await memSvc.UpsertChildMemoryAsync(profileA.Id, new UpsertMemoryRequest
        {
            Category = AIMemoryCategories.Interest,
            Key = "expired_item",
            Value = "Old expired interest",
            ExpiresAt = DateTime.UtcNow.AddMinutes(-5)
        });
        var activeAfterExpiry = await memSvc.GetChildMemoriesAsync(profileA.Id);
        Assert.DoesNotContain(activeAfterExpiry, m => m.Key == "expired_item");

        // 6. Parent-child separation: Parent Buddy never sees child memories
        Assert.Empty(await memSvc.GetParentMemoriesAsync(parentA.Id));
    }

    [Fact]
    public async Task ConversationSummarization_AndCrossConversationMemory_RemainStrictlySeparated()
    {
        var (db, conn, parentA, _, profileA) = await TestDbContextFactory.CreateSeededTestContextAsync();
        using var _ = conn;
        using var __ = db;

        var memSvc = new AIMemoryService(db);
        var evidenceSvc = new WellbeingEvidenceService(db);
        var contextSvc = new AIContextService(db, evidenceSvc);
        var formatter = new AIContextFormatter();
        var planSvc = new ActionPlanService(db);
        var gemini = new CapturingP3Gemini();

        var chatSvc = new ChatService(db, gemini, contextSvc, formatter, null, memSvc, planSvc);
        var parentBuddySvc = new ParentBuddyService(db, gemini, contextSvc, formatter, null, memSvc, planSvc);

        // Build up 6 messages in conv-a to trigger bounded conversation summarization
        for (int i = 1; i <= 6; i++)
        {
            await chatSvc.SendMessageAsync(profileA.Id, $"I like playing chess day {i}", "conv-a");
        }

        // Start a brand new conversation conv-b -> receives cross-conversation memory & summary
        await chatSvc.SendMessageAsync(profileA.Id, "Hi Buddy, what should we talk about?", "conv-b");
        Assert.NotNull(gemini.LastChildContext);
        Assert.Contains("playing chess", gemini.LastChildContext);
        Assert.Contains("Topics discussed:", gemini.LastChildContext);

        // Parent Buddy must NEVER receive child conversation summaries or child memories
        await parentBuddySvc.SendMessageAsync(parentA.Id, "How can I support my child?", "pconv-1", profileA.Id);
        Assert.NotNull(gemini.LastParentContext);
        Assert.DoesNotContain("Topics discussed:", gemini.LastParentContext);
        Assert.DoesNotContain("playing chess", gemini.LastParentContext);
    }

    [Fact]
    public async Task FeedbackPersonalization_AvoidsUnhelpfulAndDuplicateRecommendations()
    {
        var (db, conn, parentA, _, profileA) = await TestDbContextFactory.CreateSeededTestContextAsync();
        using var _ = conn;
        using var __ = db;

        var planSvc = new ActionPlanService(db);
        var plan = await planSvc.CreatePlanAsync(parentA.Id, new CreateActionPlanRequest
        {
            ChildProfileId = profileA.Id,
            Title = "Initial Plan",
            Items = new List<CreateActionItemRequest>
            {
                new() { Title = "5-Minute Calm Breathing Break", Category = ActionItemCategories.Relaxation, RecurrenceType = RecurrenceTypes.None },
                new() { Title = "Stretching Break", Category = ActionItemCategories.PhysicalActivity, RecurrenceType = RecurrenceTypes.None }
            }
        });

        // Child rates Relaxation item as unhelpful (1/5)
        await planSvc.RecordChildCompletionAsync(profileA.Id, plan.Items[0].Id, new SubmitCompletionRequest
        {
            Status = ActionItemCompletionStatuses.Completed,
            HelpfulnessRating = 1,
            Feedback = "Didn't help me relax"
        });
        await planSvc.RecordChildCompletionAsync(profileA.Id, plan.Items[1].Id, new SubmitCompletionRequest
        {
            Status = ActionItemCompletionStatuses.Skipped
        });

        var feedbackSummary = await planSvc.GetChildFeedbackSummaryAsync(profileA.Id);
        Assert.Contains(ActionItemCategories.Relaxation, feedbackSummary.UnhelpfulOrSkippedCategories);
        Assert.Contains("5-Minute Calm Breathing Break", feedbackSummary.RecentAssignedTitles);
        Assert.Contains("5-Minute Calm Breathing Break", feedbackSummary.RecentCompletedTitles);
        Assert.Contains("Stretching Break", feedbackSummary.RecentSkippedTitles);

        var evidenceSvc = new WellbeingEvidenceService(db);
        var contextSvc = new AIContextService(db, evidenceSvc);
        var formatter = new AIContextFormatter();
        var suggestionSvc = new ActionPlanSuggestionService(db, contextSvc, formatter, new FailingP3Gemini(), planSvc);

        // Fallback suggestions should avoid Relaxation and avoid duplicate title
        var suggestions = await suggestionSvc.GenerateSuggestionsAsync(parentA.Id, profileA.Id);
        Assert.NotEmpty(suggestions);
        Assert.DoesNotContain(suggestions, s => s.SuggestedTitle == "5-Minute Calm Breathing Break");
        Assert.DoesNotContain(suggestions, s => s.Category == ActionItemCategories.Relaxation);
    }

    private sealed class CapturingP3Gemini : IGeminiAiService
    {
        public string? LastChildContext { get; private set; }
        public string? LastParentContext { get; private set; }

        public Task<string> GenerateBuddyReplyAsync(ChildProfile childProfile, string userMessage, List<ChatMessage> conversationHistory)
            => GenerateBuddyReplyAsync(childProfile, userMessage, conversationHistory, null);

        public Task<string> GenerateBuddyReplyAsync(ChildProfile childProfile, string userMessage, List<ChatMessage> conversationHistory, string? formattedContext)
        {
            LastChildContext = formattedContext;
            return Task.FromResult("Buddy reply");
        }

        public Task<string> GenerateParentBuddyReplyAsync(ApplicationUser parentUser, string userMessage, List<ParentChatMessage> conversationHistory)
            => GenerateParentBuddyReplyAsync(parentUser, userMessage, conversationHistory, null);

        public Task<string> GenerateParentBuddyReplyAsync(ApplicationUser parentUser, string userMessage, List<ParentChatMessage> conversationHistory, string? formattedContext)
        {
            LastParentContext = formattedContext;
            return Task.FromResult("Parent Buddy reply");
        }

        public Task<List<AssessmentQuestionItem>> GenerateQuestionsAsync(ChildProfile childProfile) => Task.FromResult(new List<AssessmentQuestionItem>());
        public Task<AIReport> GenerateReportAsync(Assessment assessment, ChildProfile childProfile, List<AssessmentAnswer> answers) => Task.FromResult(new AIReport());
        public Task<JournalSentimentResult?> AnalyzeJournalSentimentAsync(string journalText, CancellationToken cancellationToken = default) => Task.FromResult<JournalSentimentResult?>(null);
        public Task<WeeklyInsightAiResult?> GenerateWeeklyInsightAsync(WeeklyAggregationResult aggregation, CancellationToken cancellationToken = default) => Task.FromResult<WeeklyInsightAiResult?>(null);
        public Task<SharedWellbeingAnalysisDto?> GenerateSharedWellbeingAnalysisAsync(WellbeingEvidenceSnapshot evidence, int childAge, string gradeOrAgeGroup, CancellationToken cancellationToken = default) => Task.FromResult<SharedWellbeingAnalysisDto?>(null);
        public Task<ChildDailyReportDto?> GenerateChildDailyReportAsync(SharedWellbeingAnalysisDto sharedAnalysis, WellbeingEvidenceSnapshot evidence, string childName, int childAge, CancellationToken cancellationToken = default) => Task.FromResult<ChildDailyReportDto?>(null);
        public Task<ParentDailySummaryDto?> GenerateParentDailySummaryAsync(SharedWellbeingAnalysisDto sharedAnalysis, ParentSafeWellbeingEvidenceDto parentSafeEvidence, string childName, int childAge, CancellationToken cancellationToken = default) => Task.FromResult<ParentDailySummaryDto?>(null);
    }

    private sealed class FailingP3Gemini : IGeminiAiService
    {
        public Task<ActionPlanSuggestionsAiResult?> GenerateActionPlanSuggestionsAsync(string parentSafeContext, int childAge, bool isSufficientForPatterns, CancellationToken cancellationToken = default)
            => Task.FromResult<ActionPlanSuggestionsAiResult?>(null);

        public Task<List<AssessmentQuestionItem>> GenerateQuestionsAsync(ChildProfile childProfile) => Task.FromResult(new List<AssessmentQuestionItem>());
        public Task<AIReport> GenerateReportAsync(Assessment assessment, ChildProfile childProfile, List<AssessmentAnswer> answers) => Task.FromResult(new AIReport());
        public Task<string> GenerateBuddyReplyAsync(ChildProfile childProfile, string userMessage, List<ChatMessage> conversationHistory) => Task.FromResult(string.Empty);
        public Task<string> GenerateParentBuddyReplyAsync(ApplicationUser parentUser, string userMessage, List<ParentChatMessage> conversationHistory) => Task.FromResult(string.Empty);
        public Task<JournalSentimentResult?> AnalyzeJournalSentimentAsync(string journalText, CancellationToken cancellationToken = default) => Task.FromResult<JournalSentimentResult?>(null);
        public Task<WeeklyInsightAiResult?> GenerateWeeklyInsightAsync(WeeklyAggregationResult aggregation, CancellationToken cancellationToken = default) => Task.FromResult<WeeklyInsightAiResult?>(null);
        public Task<SharedWellbeingAnalysisDto?> GenerateSharedWellbeingAnalysisAsync(WellbeingEvidenceSnapshot evidence, int childAge, string gradeOrAgeGroup, CancellationToken cancellationToken = default) => Task.FromResult<SharedWellbeingAnalysisDto?>(null);
        public Task<ChildDailyReportDto?> GenerateChildDailyReportAsync(SharedWellbeingAnalysisDto sharedAnalysis, WellbeingEvidenceSnapshot evidence, string childName, int childAge, CancellationToken cancellationToken = default) => Task.FromResult<ChildDailyReportDto?>(null);
        public Task<ParentDailySummaryDto?> GenerateParentDailySummaryAsync(SharedWellbeingAnalysisDto sharedAnalysis, ParentSafeWellbeingEvidenceDto parentSafeEvidence, string childName, int childAge, CancellationToken cancellationToken = default) => Task.FromResult<ParentDailySummaryDto?>(null);
    }
}
