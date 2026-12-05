using DotNet_Project.Models;
using Microsoft.AspNetCore.Identity.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Data;

public class ApplicationDbContext(DbContextOptions<ApplicationDbContext> options)
    : IdentityDbContext<ApplicationUser>(options)
{
    public DbSet<ChildProfile> ChildProfiles => Set<ChildProfile>();
    public DbSet<MoodEntry> MoodEntries => Set<MoodEntry>();
    public DbSet<Assessment> Assessments => Set<Assessment>();
    public DbSet<AssessmentAnswer> AssessmentAnswers => Set<AssessmentAnswer>();
    public DbSet<JournalEntry> JournalEntries => Set<JournalEntry>();
    public DbSet<JournalSentimentAnalysis> JournalSentimentAnalyses => Set<JournalSentimentAnalysis>();
    public DbSet<AIReport> AIReports => Set<AIReport>();
    public DbSet<ChatMessage> ChatMessages => Set<ChatMessage>();
    public DbSet<ParentGuidanceReport> ParentGuidanceReports => Set<ParentGuidanceReport>();
    public DbSet<ExerciseSession> ExerciseSessions => Set<ExerciseSession>();
    public DbSet<WeeklyInsight> WeeklyInsights => Set<WeeklyInsight>();
    public DbSet<SupportRequest> SupportRequests => Set<SupportRequest>();
    public DbSet<ParentChatMessage> ParentChatMessages => Set<ParentChatMessage>();
    public DbSet<DailyWellbeingReport> DailyWellbeingReports => Set<DailyWellbeingReport>();
    public DbSet<WellbeingActionPlan> WellbeingActionPlans => Set<WellbeingActionPlan>();
    public DbSet<WellbeingActionItem> WellbeingActionItems => Set<WellbeingActionItem>();
    public DbSet<ActionItemCompletion> ActionItemCompletions => Set<ActionItemCompletion>();
    public DbSet<ActionPlanSuggestion> ActionPlanSuggestions => Set<ActionPlanSuggestion>();
    public DbSet<AIMemoryItem> AIMemoryItems => Set<AIMemoryItem>();
    public DbSet<VoiceSession> VoiceSessions => Set<VoiceSession>();
    public DbSet<VoiceSessionEvent> VoiceSessionEvents => Set<VoiceSessionEvent>();
    public DbSet<EmotionalObservation> EmotionalObservations => Set<EmotionalObservation>();
    public DbSet<WorkflowInstance> WorkflowInstances => Set<WorkflowInstance>();
    public DbSet<WorkerActionExecution> WorkerActionExecutions => Set<WorkerActionExecution>();
    public DbSet<WorkerActionConfirmation> WorkerActionConfirmations => Set<WorkerActionConfirmation>();

    protected override void OnModelCreating(ModelBuilder builder)
    {
        base.OnModelCreating(builder);

        builder.Entity<ApplicationUser>().Property(x => x.FullName).HasMaxLength(200).IsRequired();
        builder.Entity<ChildProfile>(e =>
        {
            e.HasIndex(x => x.ChildUserId).IsUnique();
            e.HasIndex(x => x.ParentUserId);
            e.Property(x => x.ChildName).HasMaxLength(200).IsRequired();
            e.Property(x => x.Gender).HasMaxLength(50);
            e.Property(x => x.GradeOrAgeGroup).HasMaxLength(100);
            e.HasOne(x => x.ParentUser).WithMany(x => x.ParentChildProfiles).HasForeignKey(x => x.ParentUserId).OnDelete(DeleteBehavior.Restrict);
            e.HasOne(x => x.ChildUser).WithOne(x => x.ChildProfile).HasForeignKey<ChildProfile>(x => x.ChildUserId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<ParentGuidanceReport>(e =>
        {
            e.Property(x => x.SourceFingerprint).HasMaxLength(64).IsRequired();
            e.HasOne(x => x.ChildProfile).WithMany().HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Cascade);
            e.HasIndex(x => new { x.ChildProfileId, x.GeneratedAt });
        });
        builder.Entity<MoodEntry>(e =>
        {
            e.Property(x => x.Mood).HasMaxLength(80).IsRequired();
            e.HasOne(x => x.ChildProfile).WithMany(x => x.MoodEntries).HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
            e.HasIndex(x => new { x.ChildProfileId, x.CreatedAt });
        });
        builder.Entity<Assessment>(e =>
        {
            e.Property(x => x.Status).HasMaxLength(40).IsRequired();
            e.HasOne(x => x.ChildProfile).WithMany(x => x.Assessments).HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
            e.HasIndex(x => new { x.ChildProfileId, x.AssessmentDate });
        });
        builder.Entity<AssessmentAnswer>(e =>
        {
            e.ToTable(t => t.HasCheckConstraint("CK_AssessmentAnswers_QuestionId", "QuestionId BETWEEN 1 AND 10"));
            e.Property(x => x.QuestionText).HasMaxLength(1000).IsRequired();
            e.Property(x => x.Answer).HasMaxLength(500).IsRequired();
            e.HasIndex(x => new { x.AssessmentId, x.QuestionId }).IsUnique();
            e.HasOne(x => x.Assessment).WithMany(x => x.Answers).HasForeignKey(x => x.AssessmentId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<JournalEntry>(e =>
        {
            e.Property(x => x.BestPart).HasMaxLength(4000).IsRequired();
            e.Property(x => x.DifficultPart).HasMaxLength(4000).IsRequired();
            e.Property(x => x.DayDescription).HasMaxLength(4000).IsRequired();
            e.Property(x => x.HelpRequired).HasMaxLength(2000);
            e.Property(x => x.Emotion).HasMaxLength(50);
            e.HasIndex(x => new { x.ChildProfileId, x.EntryDate }).IsUnique();
            e.HasOne(x => x.ChildProfile).WithMany(x => x.JournalEntries).HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<JournalSentimentAnalysis>(e =>
        {
            e.Property(x => x.Sentiment).HasMaxLength(20).IsRequired();
            e.Property(x => x.EmotionIndicators).HasMaxLength(500).IsRequired();
            e.Property(x => x.AIInsight).HasMaxLength(1000).IsRequired();
            e.HasIndex(x => x.JournalEntryId).IsUnique();
            e.HasOne(x => x.JournalEntry).WithOne(x => x.SentimentAnalysis).HasForeignKey<JournalSentimentAnalysis>(x => x.JournalEntryId).OnDelete(DeleteBehavior.Cascade);
        });
        builder.Entity<AIReport>(e =>
        {
            e.Property(x => x.AssessmentId).IsRequired();
            e.Property(x => x.OverallPattern).HasMaxLength(50);
            e.Property(x => x.CategoryScoresJson).HasMaxLength(2000);
            e.HasIndex(x => x.AssessmentId).IsUnique();
            e.HasOne(x => x.Assessment).WithOne(x => x.AIReport).HasForeignKey<AIReport>(x => x.AssessmentId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<ChatMessage>(e =>
        {
            e.Property(x => x.ConversationId).HasMaxLength(100).IsRequired();
            e.Property(x => x.Sender).HasMaxLength(40).IsRequired();
            e.Property(x => x.Message).HasMaxLength(4000).IsRequired();
            e.HasIndex(x => new { x.ChildProfileId, x.ConversationId, x.CreatedAt });
            e.HasOne(x => x.ChildProfile).WithMany(x => x.ChatMessages).HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<ExerciseSession>(e =>
        {
            e.Property(x => x.ExerciseType).HasMaxLength(40).IsRequired();
            e.HasIndex(x => new { x.ChildProfileId, x.CompletedAt });
            e.HasOne(x => x.ChildProfile).WithMany(x => x.ExerciseSessions).HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<WeeklyInsight>(e =>
        {
            e.Property(x => x.Summary).HasMaxLength(2000).IsRequired();
            e.Property(x => x.ObservationsJson).HasMaxLength(4000).IsRequired();
            e.Property(x => x.AreasForSupportJson).HasMaxLength(4000).IsRequired();
            e.Property(x => x.RecommendationsJson).HasMaxLength(4000).IsRequired();
            e.Property(x => x.DataLimitationsJson).HasMaxLength(2000).IsRequired();
            e.HasIndex(x => new { x.ChildProfileId, x.WeekStartDate }).IsUnique();
            e.HasOne(x => x.ChildProfile).WithMany(x => x.WeeklyInsights).HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<SupportRequest>(e =>
        {
            e.Property(x => x.Reason).HasMaxLength(120).IsRequired();
            e.Property(x => x.Message).HasMaxLength(500);
            e.Property(x => x.ParentResponse).HasMaxLength(500);
            e.HasIndex(x => new { x.ParentUserId, x.Status, x.CreatedAt });
            e.HasIndex(x => new { x.ChildUserId, x.CreatedAt });
            e.HasOne(x => x.ChildProfile).WithMany().HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
            e.HasOne(x => x.ChildUser).WithMany().HasForeignKey(x => x.ChildUserId).OnDelete(DeleteBehavior.Restrict);
            e.HasOne(x => x.ParentUser).WithMany().HasForeignKey(x => x.ParentUserId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<ParentChatMessage>(e =>
        {
            e.Property(x => x.ConversationId).HasMaxLength(100).IsRequired();
            e.Property(x => x.Sender).HasMaxLength(40).IsRequired();
            e.Property(x => x.Message).HasMaxLength(2000).IsRequired();
            e.HasIndex(x => new { x.ParentUserId, x.ConversationId, x.CreatedAt });
            e.HasOne(x => x.ParentUser).WithMany().HasForeignKey(x => x.ParentUserId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<DailyWellbeingReport>(e =>
        {
            e.Property(x => x.GenerationStatus).HasMaxLength(40).IsRequired();
            e.Property(x => x.PromptVersion).HasMaxLength(30).IsRequired();
            e.Property(x => x.ModelName).HasMaxLength(100).IsRequired();
            e.Property(x => x.ErrorCode).HasMaxLength(100);
            e.HasIndex(x => new { x.ChildProfileId, x.ReportDate }).IsUnique();
            e.HasOne(x => x.ChildProfile).WithMany(x => x.DailyWellbeingReports).HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<WellbeingActionPlan>(e =>
        {
            e.Property(x => x.Title).HasMaxLength(200).IsRequired();
            e.Property(x => x.Description).HasMaxLength(1000);
            e.Property(x => x.Goal).HasMaxLength(500);
            e.Property(x => x.Status).HasMaxLength(30).IsRequired();
            e.HasIndex(x => new { x.ChildProfileId, x.Status });
            e.HasIndex(x => new { x.CreatedByParentUserId, x.Status });
            e.HasOne(x => x.ChildProfile).WithMany().HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
            e.HasOne(x => x.CreatedByParentUser).WithMany().HasForeignKey(x => x.CreatedByParentUserId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<WellbeingActionItem>(e =>
        {
            e.Property(x => x.Title).HasMaxLength(200).IsRequired();
            e.Property(x => x.Description).HasMaxLength(1000);
            e.Property(x => x.Instructions).HasMaxLength(2000);
            e.Property(x => x.Category).HasMaxLength(60).IsRequired();
            e.Property(x => x.RecurrenceType).HasMaxLength(20).IsRequired();
            e.HasIndex(x => new { x.ActionPlanId, x.DisplayOrder });
            e.HasOne(x => x.ActionPlan).WithMany(p => p.Items).HasForeignKey(x => x.ActionPlanId).OnDelete(DeleteBehavior.Cascade);
        });
        builder.Entity<ActionItemCompletion>(e =>
        {
            e.Property(x => x.Status).HasMaxLength(20).IsRequired();
            e.Property(x => x.Feedback).HasMaxLength(1000);
            e.HasIndex(x => new { x.ActionItemId, x.ChildProfileId, x.OccurrenceDate }).IsUnique();
            e.HasIndex(x => new { x.ChildProfileId, x.Status });
            e.HasOne(x => x.ActionItem).WithMany(i => i.Completions).HasForeignKey(x => x.ActionItemId).OnDelete(DeleteBehavior.Cascade);
            e.HasOne(x => x.ChildProfile).WithMany().HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<ActionPlanSuggestion>(e =>
        {
            e.Property(x => x.SuggestedTitle).HasMaxLength(200).IsRequired();
            e.Property(x => x.SuggestedDescription).HasMaxLength(1000);
            e.Property(x => x.SuggestedInstructions).HasMaxLength(1500);
            e.Property(x => x.Category).HasMaxLength(60).IsRequired();
            e.Property(x => x.SuggestedFrequency).HasMaxLength(20).IsRequired();
            e.Property(x => x.Reasoning).HasMaxLength(500);
            e.Property(x => x.SourceContext).HasMaxLength(1000);
            e.Property(x => x.Status).HasMaxLength(30).IsRequired();
            e.Property(x => x.ReviewedByParentUserId).HasMaxLength(450);
            e.HasIndex(x => new { x.ChildProfileId, x.Status, x.GeneratedAt });
            e.HasOne(x => x.ChildProfile).WithMany().HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<AIMemoryItem>(e =>
        {
            e.Property(x => x.OwnerType).HasMaxLength(20).IsRequired();
            e.Property(x => x.Category).HasMaxLength(50).IsRequired();
            e.Property(x => x.Key).HasMaxLength(100).IsRequired();
            e.Property(x => x.Value).HasMaxLength(500).IsRequired();
            e.Property(x => x.SourceType).HasMaxLength(40).IsRequired();
            e.Property(x => x.Confidence).HasMaxLength(20).IsRequired();
            e.Property(x => x.SourceConversationId).HasMaxLength(100);
            e.HasIndex(x => new { x.OwnerType, x.ChildProfileId, x.Category });
            e.HasIndex(x => new { x.OwnerType, x.ParentUserId, x.Category });
            e.HasIndex(x => x.ExpiresAt);
            e.HasOne(x => x.ChildProfile).WithMany().HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
            e.HasOne(x => x.ParentUser).WithMany().HasForeignKey(x => x.ParentUserId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<VoiceSession>(e =>
        {
            e.Property(x => x.SessionId).HasMaxLength(64).IsRequired();
            e.Property(x => x.UserId).HasMaxLength(450).IsRequired();
            e.Property(x => x.VoiceMode).HasMaxLength(30).IsRequired();
            e.Property(x => x.PreferredLanguage).HasMaxLength(20).IsRequired();
            e.Property(x => x.ConversationId).HasMaxLength(100).IsRequired();
            e.Property(x => x.LiveKitRoomName).HasMaxLength(100).IsRequired();
            e.Property(x => x.Status).HasMaxLength(30).IsRequired();
            e.Property(x => x.MetadataJson).HasMaxLength(1000);
            e.HasIndex(x => x.SessionId).IsUnique();
            e.HasIndex(x => new { x.UserId, x.Status, x.StartedAt });
            e.HasOne(x => x.User).WithMany().HasForeignKey(x => x.UserId).OnDelete(DeleteBehavior.Restrict);
            e.HasOne(x => x.ChildProfile).WithMany().HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Restrict);
        });
        builder.Entity<VoiceSessionEvent>(e =>
        {
            e.Property(x => x.EventType).HasMaxLength(50).IsRequired();
            e.Property(x => x.Metadata).HasMaxLength(500);
            e.HasIndex(x => new { x.VoiceSessionId, x.OccurredAt });
            e.HasOne(x => x.VoiceSession).WithMany(s => s.Events).HasForeignKey(x => x.VoiceSessionId).OnDelete(DeleteBehavior.Cascade);
        });
        builder.Entity<EmotionalObservation>(e =>
        {
            e.Property(x => x.SourceTurnId).HasMaxLength(64).IsRequired();
            e.Property(x => x.Origin).HasMaxLength(24).IsRequired();
            e.Property(x => x.State).HasMaxLength(40).IsRequired();
            e.Property(x => x.EvidenceStrength).HasMaxLength(16).IsRequired();
            e.Property(x => x.EvidenceQuality).HasMaxLength(16).IsRequired();
            e.Property(x => x.Uncertainty).HasMaxLength(16).IsRequired();
            e.Property(x => x.CorrectionStatus).HasMaxLength(16).IsRequired();
            e.HasIndex(x => new { x.VoiceSessionId, x.SourceTurnId }).IsUnique();
            e.HasIndex(x => new { x.ChildProfileId, x.CreatedAtUtc });
            e.HasIndex(x => x.ExpiresAtUtc);
            e.HasOne(x => x.ChildProfile).WithMany(x => x.EmotionalObservations).HasForeignKey(x => x.ChildProfileId).OnDelete(DeleteBehavior.Cascade);
            e.HasOne(x => x.VoiceSession).WithMany(x => x.EmotionalObservations).HasForeignKey(x => x.VoiceSessionId).OnDelete(DeleteBehavior.Cascade);
        });
        builder.Entity<WorkflowInstance>(e =>
        {
            e.Property(x => x.WorkflowId).HasMaxLength(64).IsRequired();
            e.Property(x => x.UserId).HasMaxLength(450).IsRequired();
            e.Property(x => x.Role).HasMaxLength(20).IsRequired();
            e.Property(x => x.BuddyMode).HasMaxLength(30).IsRequired();
            e.Property(x => x.SessionId).HasMaxLength(120).IsRequired();
            e.Property(x => x.WorkflowType).HasMaxLength(80).IsRequired();
            e.Property(x => x.State).HasMaxLength(40).IsRequired();
            e.Property(x => x.CorrelationId).HasMaxLength(64);
            e.HasIndex(x => x.WorkflowId).IsUnique();
            e.HasIndex(x => new { x.UserId, x.SessionId, x.State });
        });
        builder.Entity<WorkerActionExecution>(e =>
        {
            e.Property(x => x.ExecutionId).HasMaxLength(64).IsRequired();
            e.Property(x => x.UserId).HasMaxLength(450).IsRequired();
            e.Property(x => x.IdempotencyKey).HasMaxLength(128).IsRequired();
            e.Property(x => x.TaskId).HasMaxLength(64).IsRequired();
            e.Property(x => x.StepId).HasMaxLength(64).IsRequired();
            e.Property(x => x.CapabilityId).HasMaxLength(100).IsRequired();
            e.Property(x => x.InputHash).HasMaxLength(64).IsRequired();
            e.Property(x => x.Status).HasMaxLength(32).IsRequired();
            e.Property(x => x.ErrorCategory).HasMaxLength(64);
            e.HasIndex(x => x.ExecutionId).IsUnique();
            e.HasIndex(x => new { x.UserId, x.IdempotencyKey }).IsUnique();
        });
        builder.Entity<WorkerActionConfirmation>(e =>
        {
            e.Property(x => x.ConfirmationToken).HasMaxLength(64).IsRequired();
            e.Property(x => x.UserId).HasMaxLength(450).IsRequired();
            e.Property(x => x.CapabilityId).HasMaxLength(100).IsRequired();
            e.Property(x => x.TaskId).HasMaxLength(64).IsRequired();
            e.Property(x => x.StepId).HasMaxLength(64).IsRequired();
            e.Property(x => x.InputHash).HasMaxLength(64).IsRequired();
            e.Property(x => x.Status).HasMaxLength(32).IsRequired();
            e.HasIndex(x => x.ConfirmationToken).IsUnique();
            e.HasIndex(x => new { x.UserId, x.CapabilityId, x.TaskId, x.StepId, x.Status });
        });
    }
}
