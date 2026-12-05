using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Services.Voice;

public interface IVoiceContextService
{
    Task<VoiceContextResponse?> BuildVoiceContextAsync(
        VoiceSession session,
        CancellationToken cancellationToken = default);

    Task<List<ChatMessageDto>> GetConversationHistoryAsync(
        VoiceSession session,
        string conversationId,
        int take = 12,
        CancellationToken cancellationToken = default);

    Task<List<AIMemoryItemDto>> GetMemoriesAsync(
        VoiceSession session,
        CancellationToken cancellationToken = default);
}

public class VoiceContextService(
    ApplicationDbContext db,
    IAIContextService aiContextService,
    IAIContextFormatter contextFormatter,
    IAIMemoryService aiMemoryService,
    IActionPlanService actionPlanService,
    IChatService chatService,
    IParentBuddyService parentBuddyService,
    IParentGuidanceService? guidanceService = null,
    IEmotionalMemoryService? emotionalMemoryService = null) : IVoiceContextService
{
    public async Task<VoiceContextResponse?> BuildVoiceContextAsync(
        VoiceSession session,
        CancellationToken cancellationToken = default)
    {
        var convId = string.IsNullOrWhiteSpace(session.ConversationId)
            ? $"voice-{session.SessionId}"
            : session.ConversationId;

        if (session.VoiceMode == VoiceModes.ChildBuddy)
        {
            if (!session.ChildProfileId.HasValue) return null;

            var childCtx = await aiContextService.BuildChildContextAsync(session.ChildProfileId.Value, cancellationToken);
            if (childCtx is null) return null;

            var memories = await aiMemoryService.GetChildMemoriesAsync(session.ChildProfileId.Value, cancellationToken);
            var feedback = await actionPlanService.GetChildFeedbackSummaryAsync(session.ChildProfileId.Value, cancellationToken);
            var plans = await actionPlanService.GetChildActivePlansAsync(session.ChildProfileId.Value, cancellationToken);
            var history = await GetConversationHistoryAsync(session, convId, 10, cancellationToken);
            EmotionalMemorySnapshot? emotionalMemory = null;
            if (emotionalMemoryService is not null)
            {
                emotionalMemory = await emotionalMemoryService.GetSnapshotAsync(
                    session.ChildProfileId.Value, days: 30, pageSize: 12, cancellationToken: cancellationToken);
            }
            var formatted = contextFormatter.FormatChildContext(childCtx);
            var memBlock = contextFormatter.FormatMemoryAndFeedback(memories, feedback);
            if (!string.IsNullOrWhiteSpace(memBlock))
            {
                formatted = string.IsNullOrWhiteSpace(formatted) ? memBlock : $"{formatted}\n\n{memBlock}";
            }

            return new VoiceContextResponse
            {
                SessionId = session.SessionId,
                ConversationId = convId,
                VoiceMode = session.VoiceMode,
                PreferredLanguage = session.PreferredLanguage,
                UserId = session.UserId,
                ChildProfileId = childCtx.ChildProfileId,
                ChildFirstName = childCtx.ChildFirstName,
                Age = childCtx.Age,
                FormattedContext = formatted,
                EmotionalMemoryContext = emotionalMemory?.IsEnabled == true
                    ? emotionalMemory.FormattedContext
                    : string.Empty,
                Memories = memories.Select(MapMemory).ToList(),
                ActiveActivities = plans.SelectMany(p => p.Items).Select(i => i.Title).Take(8).ToList(),
                ActivityFeedback = feedback is null ? null : new VoiceActivityFeedbackDto
                {
                    RecentCompletedTitles = feedback.RecentCompletedTitles,
                    RecentSkippedTitles = feedback.RecentSkippedTitles,
                    UnhelpfulOrSkippedCategories = feedback.UnhelpfulOrSkippedCategories.Take(8).ToList()
                },
                RecentConversation = history
            };
        }

        // ParentBuddy: strictly parent-safe context, never child memories or private child chats/journals
        var children = await db.ChildProfiles
            .AsNoTracking()
            .Where(c => c.ParentUserId == session.UserId)
            .OrderBy(c => c.ChildName)
            .Select(c => new { c.Id, c.ChildName, c.DateOfBirth })
            .ToListAsync(cancellationToken);

        var parentMemories = await aiMemoryService.GetParentMemoriesAsync(session.UserId, cancellationToken);
        var parentHistory = await GetConversationHistoryAsync(session, convId, 10, cancellationToken);

        string formattedParent = string.Empty;
        ActionPlanFeedbackSummary? childFeedback = null;
        int? age = null;
        string childFirst = string.Empty;

        if (session.ChildProfileId.HasValue && children.Any(c => c.Id == session.ChildProfileId.Value))
        {
            var parentCtx = await aiContextService.BuildParentContextAsync(
                session.UserId, session.ChildProfileId.Value, cancellationToken);
            if (parentCtx is not null)
            {
                formattedParent = contextFormatter.FormatParentContext(parentCtx);
                age = parentCtx.Age;
                childFirst = parentCtx.ChildName.Split(' ', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault() ?? "";
                childFeedback = await actionPlanService.GetChildFeedbackSummaryAsync(session.ChildProfileId.Value, cancellationToken);
            }
        }

        var parentMemBlock = contextFormatter.FormatMemoryAndFeedback(parentMemories, childFeedback);
        if (!string.IsNullOrWhiteSpace(parentMemBlock))
        {
            formattedParent = string.IsNullOrWhiteSpace(formattedParent)
                ? parentMemBlock
                : $"{formattedParent}\n\n{parentMemBlock}";
        }

        // Report guidance goes first so it survives any downstream length limit.
        if (session.ChildProfileId.HasValue && guidanceService is not null)
        {
            var guidance = guidanceService.FormatForAssistant(
                await guidanceService.GetOrGenerateAsync(session.UserId, session.ChildProfileId.Value, cancellationToken));
            if (!string.IsNullOrWhiteSpace(guidance))
            {
                formattedParent = $"{guidance}\n\n{formattedParent}".TrimEnd();
            }
        }

        return new VoiceContextResponse
        {
            SessionId = session.SessionId,
            ConversationId = convId,
            VoiceMode = session.VoiceMode,
            PreferredLanguage = session.PreferredLanguage,
            UserId = session.UserId,
            ChildProfileId = session.ChildProfileId,
            ChildFirstName = childFirst,
            Age = age,
            FormattedContext = formattedParent,
            Memories = parentMemories.Select(MapMemory).ToList(),
            LinkedChildren = children.Select(c => new VoiceLinkedChildDto
            {
                ChildProfileId = c.Id,
                ChildFirstName = c.ChildName.Split(' ', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault() ?? c.ChildName,
                Age = Math.Max(0, ChildProfilePolicy.CalculateAge(c.DateOfBirth))
            }).ToList(),
            RecentConversation = parentHistory
        };
    }

    public async Task<List<ChatMessageDto>> GetConversationHistoryAsync(
        VoiceSession session,
        string conversationId,
        int take = 12,
        CancellationToken cancellationToken = default)
    {
        var limit = Math.Clamp(take, 1, 30);
        if (session.VoiceMode == VoiceModes.ChildBuddy)
        {
            if (!session.ChildProfileId.HasValue) return new();
            var history = await chatService.GetHistoryAsync(session.ChildProfileId.Value, conversationId);
            return history.Messages.TakeLast(limit).ToList();
        }

        var parentHistory = await parentBuddyService.GetHistoryAsync(session.UserId, conversationId);
        return parentHistory.Messages.TakeLast(limit).ToList();
    }

    public async Task<List<AIMemoryItemDto>> GetMemoriesAsync(
        VoiceSession session,
        CancellationToken cancellationToken = default)
    {
        if (session.VoiceMode == VoiceModes.ChildBuddy)
        {
            if (!session.ChildProfileId.HasValue) return new();
            var items = await aiMemoryService.GetChildMemoriesAsync(session.ChildProfileId.Value, cancellationToken);
            return items.Select(MapMemory).ToList();
        }

        var parentItems = await aiMemoryService.GetParentMemoriesAsync(session.UserId, cancellationToken);
        return parentItems.Select(MapMemory).ToList();
    }

    private static AIMemoryItemDto MapMemory(AIMemoryItem m) => new()
    {
        Id = m.Id,
        Category = m.Category,
        Key = m.Key,
        Value = m.Value,
        SourceType = m.SourceType,
        Confidence = m.Confidence,
        ExpiresAt = m.ExpiresAt,
        UpdatedAt = m.UpdatedAt
    };
}
