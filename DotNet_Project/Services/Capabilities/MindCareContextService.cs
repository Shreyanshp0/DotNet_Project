using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Services.Capabilities;

public interface IMindCareContextService
{
    Task<string?> ResolveActiveConversationIdAsync(
        string userId,
        string role,
        string? requestedConversationId = null,
        CancellationToken cancellationToken = default);

    Task<MindCareResolvedContextDto> ResolveContextAsync(
        string userId,
        string role,
        string? conversationId,
        int? requestedChildId = null,
        string authSource = "asp_net_identity",
        CancellationToken cancellationToken = default);

    Task SaveConversationContextAsync(
        string userId,
        string role,
        string conversationId,
        ConversationContextDto context,
        CancellationToken cancellationToken = default);

    Task ClearConversationContextAsync(
        string userId,
        string? conversationId,
        CancellationToken cancellationToken = default);
}

public sealed class MindCareContextService(ApplicationDbContext db) : IMindCareContextService
{
    private const string ContextWorkflowType = "BuddyConversationContext";
    private static readonly TimeSpan PendingClarificationTtl = TimeSpan.FromHours(2);
    private static readonly string[] ParentSafeCategories =
        ["weekly_insights", "daily_insights", "latest_reports", "assessment_history", "mood_trends", "child_profile"];
    private static readonly string[] ChildSelfCategories =
        ["journal", "mood", "assessment", "insights", "relaxation", "profile"];

    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        PropertyNameCaseInsensitive = true
    };

    private static string? NormalizeConversationId(string? conversationId)
    {
        if (string.IsNullOrWhiteSpace(conversationId)) return null;
        var trimmed = conversationId.Trim();
        return string.Equals(trimmed, "default", StringComparison.OrdinalIgnoreCase) ? null : trimmed;
    }

    public async Task<string?> ResolveActiveConversationIdAsync(
        string userId,
        string role,
        string? requestedConversationId = null,
        CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(userId)) return null;

        var completedWfIds = await db.WorkflowInstances
            .AsNoTracking()
            .Where(w => w.UserId == userId &&
                        w.WorkflowType == ContextWorkflowType &&
                        w.State == WorkflowStates.Completed)
            .Select(w => w.WorkflowId)
            .ToListAsync(cancellationToken);
        var endedSet = completedWfIds.ToHashSet(StringComparer.Ordinal);

        bool IsEnded(string? convId) =>
            !string.IsNullOrWhiteSpace(convId) && endedSet.Contains(BuildContextWorkflowId(userId, convId));

        var normalizedRequested = NormalizeConversationId(requestedConversationId);
        if (normalizedRequested is not null && !IsEnded(normalizedRequested))
        {
            return normalizedRequested;
        }

        // 1. Active voice session (authoritative for ongoing voice continuity)
        var activeVoiceConv = await db.VoiceSessions
            .AsNoTracking()
            .Where(s => s.UserId == userId && s.Status == VoiceSessionStatuses.Active)
            .OrderByDescending(s => s.StartedAt)
            .Select(s => s.ConversationId)
            .FirstOrDefaultAsync(cancellationToken);
        var normalizedVoice = NormalizeConversationId(activeVoiceConv);
        if (normalizedVoice is not null && !IsEnded(normalizedVoice))
        {
            return normalizedVoice;
        }

        // 2. Running durable conversation context
        var runningContexts = await db.WorkflowInstances
            .AsNoTracking()
            .Where(w => w.UserId == userId &&
                        w.WorkflowType == ContextWorkflowType &&
                        w.State == WorkflowStates.Running)
            .OrderByDescending(w => w.UpdatedAt)
            .Take(5)
            .Select(w => new { w.SessionId, w.StepsJson })
            .ToListAsync(cancellationToken);

        foreach (var ctxRow in runningContexts)
        {
            string? candidate = NormalizeConversationId(ctxRow.SessionId);
            if (!string.IsNullOrWhiteSpace(ctxRow.StepsJson))
            {
                try
                {
                    var dto = JsonSerializer.Deserialize<ConversationContextDto>(ctxRow.StepsJson, JsonOpts);
                    candidate = NormalizeConversationId(dto?.ConversationId) ?? candidate;
                }
                catch
                {
                    // Ignore malformed context JSON and fall back to SessionId
                }
            }
            if (candidate is not null && !IsEnded(candidate))
            {
                return candidate;
            }
        }

        // 3. Most recent non-ended message conversation (legacy continuity without resurrecting ended conversations)
        if (string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase))
        {
            var recentParentConvs = await db.ParentChatMessages
                .AsNoTracking()
                .Where(m => m.ParentUserId == userId)
                .OrderByDescending(m => m.CreatedAt)
                .Take(20)
                .Select(m => m.ConversationId)
                .ToListAsync(cancellationToken);

            foreach (var cid in recentParentConvs)
            {
                var norm = NormalizeConversationId(cid);
                if (norm is not null && !IsEnded(norm))
                {
                    return norm;
                }
            }
        }
        else
        {
            var childIds = await db.ChildProfiles
                .AsNoTracking()
                .Where(c => c.ChildUserId == userId)
                .Select(c => c.Id)
                .ToListAsync(cancellationToken);

            if (childIds.Count > 0)
            {
                var recentChildConvs = await db.ChatMessages
                    .AsNoTracking()
                    .Where(m => childIds.Contains(m.ChildProfileId))
                    .OrderByDescending(m => m.CreatedAt)
                    .Take(20)
                    .Select(m => m.ConversationId)
                    .ToListAsync(cancellationToken);

                foreach (var cid in recentChildConvs)
                {
                    var norm = NormalizeConversationId(cid);
                    if (norm is not null && !IsEnded(norm))
                    {
                        return norm;
                    }
                }
            }
        }

        return null;
    }

    public async Task<MindCareResolvedContextDto> ResolveContextAsync(
        string userId,
        string role,
        string? conversationId,
        int? requestedChildId = null,
        string authSource = "asp_net_identity",
        CancellationToken cancellationToken = default)
    {
        var user = await db.Users
            .AsNoTracking()
            .Where(u => u.Id == userId)
            .Select(u => new { u.FullName })
            .FirstOrDefaultAsync(cancellationToken);

        List<LinkedChildContextDto> linkedChildren;
        List<int> authorizedIds;
        int? activeChildId = null;

        if (string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase))
        {
            linkedChildren = await db.ChildProfiles
                .AsNoTracking()
                .Where(c => c.ParentUserId == userId)
                .OrderBy(c => c.ChildName)
                .Select(c => new LinkedChildContextDto
                {
                    ChildProfileId = c.Id,
                    ChildName = c.ChildName,
                    AgeGroup = c.GradeOrAgeGroup
                })
                .ToListAsync(cancellationToken);

            authorizedIds = linkedChildren.Select(c => c.ChildProfileId).ToList();
        }
        else
        {
            linkedChildren = await db.ChildProfiles
                .AsNoTracking()
                .Where(c => c.ChildUserId == userId)
                .Select(c => new LinkedChildContextDto
                {
                    ChildProfileId = c.Id,
                    ChildName = c.ChildName,
                    AgeGroup = c.GradeOrAgeGroup
                })
                .ToListAsync(cancellationToken);

            authorizedIds = linkedChildren.Select(c => c.ChildProfileId).ToList();
            activeChildId = authorizedIds.FirstOrDefault();
            if (activeChildId == 0) activeChildId = null;
        }

        ConversationContextDto? convContext = null;
        var normalizedConvId = NormalizeConversationId(conversationId);
        if (normalizedConvId is not null)
        {
            var wfId = BuildContextWorkflowId(userId, normalizedConvId);
            // Do not hard-drop an ongoing logical conversation when temporary workflow TTL expires;
            // only completed conversations are ended, while stale temporary clarifications expire independently.
            var saved = await db.WorkflowInstances
                .AsNoTracking()
                .Where(w => w.WorkflowId == wfId &&
                            w.UserId == userId &&
                            w.WorkflowType == ContextWorkflowType)
                .FirstOrDefaultAsync(cancellationToken);

            if (saved is not null && string.Equals(saved.State, WorkflowStates.Completed, StringComparison.OrdinalIgnoreCase))
            {
                convContext = new ConversationContextDto
                {
                    ConversationId = normalizedConvId,
                    IsEnded = true
                };
            }
            else if (saved is not null && string.Equals(saved.State, WorkflowStates.Running, StringComparison.OrdinalIgnoreCase) && !string.IsNullOrWhiteSpace(saved.StepsJson))
            {
                try
                {
                    convContext = JsonSerializer.Deserialize<ConversationContextDto>(saved.StepsJson, JsonOpts);
                }
                catch
                {
                    convContext = null;
                }
            }

            convContext ??= new ConversationContextDto { ConversationId = normalizedConvId };
            convContext.ConversationId = normalizedConvId;

            if (!convContext.IsEnded)
            {
                // Expire stale temporary clarification without wiping logical conversation/child/report state
                if (!string.IsNullOrWhiteSpace(convContext.PendingClarification?.CreatedAtUtc) &&
                    DateTime.TryParse(convContext.PendingClarification.CreatedAtUtc, out var createdAt) &&
                    createdAt.ToUniversalTime() < DateTime.UtcNow.Subtract(PendingClarificationTtl))
                {
                    convContext.PendingClarification = null;
                }
                else if (saved is not null && saved.ExpiresAt <= DateTime.UtcNow && convContext.PendingClarification is not null && string.IsNullOrWhiteSpace(convContext.PendingClarification.CreatedAtUtc))
                {
                    convContext.PendingClarification = null;
                }

                // Revalidate active child ownership against current authorized list
                if (convContext.ActiveChildProfileId.HasValue && !authorizedIds.Contains(convContext.ActiveChildProfileId.Value))
                {
                    convContext.ActiveChildProfileId = null;
                    convContext.ActiveChildName = null;
                    convContext.LastReport = null;
                }

                // Explicit requested child (e.g., from voice child selector) overrides if owned
                if (requestedChildId.HasValue && authorizedIds.Contains(requestedChildId.Value))
                {
                    var matched = linkedChildren.First(c => c.ChildProfileId == requestedChildId.Value);
                    convContext.ActiveChildProfileId = matched.ChildProfileId;
                    convContext.ActiveChildName = matched.ChildName;
                }

                // Populate active child name if missing
                if (convContext.ActiveChildProfileId.HasValue && string.IsNullOrWhiteSpace(convContext.ActiveChildName))
                {
                    convContext.ActiveChildName = linkedChildren
                        .FirstOrDefault(c => c.ChildProfileId == convContext.ActiveChildProfileId.Value)?.ChildName;
                }
            }

            var historyChildId = string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase)
                ? (convContext.ActiveChildProfileId ?? (requestedChildId.HasValue && authorizedIds.Contains(requestedChildId.Value) ? requestedChildId : null))
                : activeChildId;

            convContext.RecentHistory = convContext.IsEnded
                ? []
                : await LoadRecentHistoryAsync(userId, role, historyChildId, convContext.ConversationId, cancellationToken);
        }

        var resolvedChildId = convContext?.IsEnded == true
            ? null
            : string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase)
                ? (convContext?.ActiveChildProfileId ?? (requestedChildId.HasValue && authorizedIds.Contains(requestedChildId.Value) ? requestedChildId : null))
                : activeChildId;

        var pendingSupportCount = string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase) && authorizedIds.Count > 0
            ? await db.SupportRequests.AsNoTracking()
                .CountAsync(s => authorizedIds.Contains(s.ChildProfileId) && s.Status == SupportRequestStatus.Pending, cancellationToken)
            : 0;

        return new MindCareResolvedContextDto
        {
            UserId = userId,
            UserRole = role,
            AuthSource = authSource,
            ParentName = user?.FullName,
            ChildProfileId = resolvedChildId,
            AuthorizedChildIds = authorizedIds,
            LinkedChildren = linkedChildren,
            AvailableCategories = string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase)
                ? [.. ParentSafeCategories]
                : [.. ChildSelfCategories],
            PendingSupportRequestsCount = pendingSupportCount,
            ConversationContext = convContext
        };
    }

    public async Task SaveConversationContextAsync(
        string userId,
        string role,
        string conversationId,
        ConversationContextDto context,
        CancellationToken cancellationToken = default)
    {
        var trimmedConvId = NormalizeConversationId(conversationId);
        if (string.IsNullOrWhiteSpace(userId) || trimmedConvId is null) return;
        var authorizedIds = string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase)
            ? await db.ChildProfiles.AsNoTracking().Where(c => c.ParentUserId == userId).Select(c => c.Id).ToListAsync(cancellationToken)
            : await db.ChildProfiles.AsNoTracking().Where(c => c.ChildUserId == userId).Select(c => c.Id).ToListAsync(cancellationToken);

        if (context.ActiveChildProfileId.HasValue && !authorizedIds.Contains(context.ActiveChildProfileId.Value))
        {
            context.ActiveChildProfileId = null;
            context.ActiveChildName = null;
        }

        context.ConversationId = trimmedConvId;
        // Do not duplicate recent_history inside StepsJson; it is always loaded authoritatively from ChatMessages/ParentChatMessages.
        var toStore = new ConversationContextDto
        {
            ConversationId = context.ConversationId,
            ActiveChildProfileId = context.ActiveChildProfileId,
            ActiveChildName = context.ActiveChildName,
            LastCapabilityId = context.LastCapabilityId,
            LastRouteKey = context.LastRouteKey,
            LastNavigatedRoute = context.LastNavigatedRoute,
            NavigationConfirmedAtUtc = context.NavigationConfirmedAtUtc,
            IsEnded = context.IsEnded,
            LastReport = context.LastReport,
            PendingClarification = context.PendingClarification is not null
                ? new PendingClarificationContextDto
                {
                    TaskId = context.PendingClarification.TaskId,
                    IntentType = context.PendingClarification.IntentType,
                    Operation = context.PendingClarification.Operation,
                    CapabilityId = context.PendingClarification.CapabilityId,
                    Parameters = context.PendingClarification.Parameters,
                    MissingInformation = context.PendingClarification.MissingInformation,
                    Question = context.PendingClarification.Question,
                    CreatedAtUtc = string.IsNullOrWhiteSpace(context.PendingClarification.CreatedAtUtc)
                        ? DateTime.UtcNow.ToString("O")
                        : context.PendingClarification.CreatedAtUtc
                }
                : null,
            PendingApprovalTaskId = context.PendingApprovalTaskId,
            RecentHistory = []
        };

        var json = JsonSerializer.Serialize(toStore, JsonOpts);
        var wfId = BuildContextWorkflowId(userId, trimmedConvId);
        var now = DateTime.UtcNow;

        var existing = await db.WorkflowInstances
            .FirstOrDefaultAsync(w => w.WorkflowId == wfId && w.UserId == userId, cancellationToken);

        if (existing is null)
        {
            db.WorkflowInstances.Add(new WorkflowInstance
            {
                WorkflowId = wfId,
                UserId = userId,
                Role = role,
                BuddyMode = string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase) ? VoiceModes.ParentBuddy : VoiceModes.ChildBuddy,
                ChildProfileId = toStore.ActiveChildProfileId,
                SessionId = trimmedConvId.Length > 120 ? trimmedConvId[..120] : trimmedConvId,
                WorkflowType = ContextWorkflowType,
                State = WorkflowStates.Running,
                StepsJson = json,
                ExpiresAt = now.AddHours(12),
                CreatedAt = now,
                UpdatedAt = now
            });
        }
        else
        {
            existing.ChildProfileId = toStore.ActiveChildProfileId;
            existing.State = WorkflowStates.Running;
            existing.StepsJson = json;
            existing.ExpiresAt = now.AddHours(12);
            existing.UpdatedAt = now;
        }

        await db.SaveChangesAsync(cancellationToken);
    }

    public async Task ClearConversationContextAsync(
        string userId,
        string? conversationId,
        CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(userId)) return;

        var normalizedConvId = NormalizeConversationId(conversationId);
        var query = db.WorkflowInstances.Where(w =>
            w.UserId == userId &&
            w.WorkflowType == ContextWorkflowType);

        if (normalizedConvId is not null)
        {
            var wfId = BuildContextWorkflowId(userId, normalizedConvId);
            query = query.Where(w => w.WorkflowId == wfId);
        }
        else
        {
            query = query.Where(w => w.State == WorkflowStates.Running);
        }

        var items = await query.ToListAsync(cancellationToken);
        var now = DateTime.UtcNow;

        if (items.Count == 0 && normalizedConvId is not null)
        {
            // Persist a Completed tombstone so ended conversations without prior worker context cannot resurrect.
            db.WorkflowInstances.Add(new WorkflowInstance
            {
                WorkflowId = BuildContextWorkflowId(userId, normalizedConvId),
                UserId = userId,
                Role = "Parent",
                BuddyMode = VoiceModes.ParentBuddy,
                SessionId = normalizedConvId.Length > 120 ? normalizedConvId[..120] : normalizedConvId,
                WorkflowType = ContextWorkflowType,
                State = WorkflowStates.Completed,
                StepsJson = JsonSerializer.Serialize(new ConversationContextDto
                {
                    ConversationId = normalizedConvId,
                    IsEnded = true
                }, JsonOpts),
                ExpiresAt = now.AddDays(30),
                CreatedAt = now,
                UpdatedAt = now
            });
            await db.SaveChangesAsync(cancellationToken);
            return;
        }

        if (items.Count == 0) return;

        foreach (var item in items)
        {
            item.State = WorkflowStates.Completed;
            item.UpdatedAt = now;
            if (!string.IsNullOrWhiteSpace(item.SessionId))
            {
                item.StepsJson = JsonSerializer.Serialize(new ConversationContextDto
                {
                    ConversationId = item.SessionId,
                    IsEnded = true
                }, JsonOpts);
            }
        }
        await db.SaveChangesAsync(cancellationToken);
    }

    private async Task<List<ConversationTurnHistoryDto>> LoadRecentHistoryAsync(
        string userId,
        string role,
        int? childProfileId,
        string conversationId,
        CancellationToken cancellationToken)
    {
        if (string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase))
        {
            var rows = await db.ParentChatMessages
                .AsNoTracking()
                .Where(m => m.ParentUserId == userId && m.ConversationId == conversationId)
                .OrderByDescending(m => m.CreatedAt)
                .Take(8)
                .Select(m => new ConversationTurnHistoryDto { Sender = m.Sender, Message = m.Message })
                .ToListAsync(cancellationToken);
            rows.Reverse();
            return rows;
        }

        if (childProfileId.HasValue)
        {
            var rows = await db.ChatMessages
                .AsNoTracking()
                .Where(m => m.ChildProfileId == childProfileId.Value && m.ConversationId == conversationId)
                .OrderByDescending(m => m.CreatedAt)
                .Take(8)
                .Select(m => new ConversationTurnHistoryDto { Sender = m.Sender, Message = m.Message })
                .ToListAsync(cancellationToken);
            rows.Reverse();
            return rows;
        }

        return [];
    }

    private static string BuildContextWorkflowId(string userId, string conversationId)
    {
        var hash = SHA256.HashData(Encoding.UTF8.GetBytes($"{userId}:{conversationId}"));
        var hex = Convert.ToHexString(hash).ToLowerInvariant();
        return $"ctx-{hex[..60]}";
    }
}
