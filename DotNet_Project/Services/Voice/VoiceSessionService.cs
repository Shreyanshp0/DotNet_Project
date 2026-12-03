using System.Security.Cryptography;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services.Capabilities;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Services.Voice;

public sealed class VoiceSessionConflictException(string message) : Exception(message);

public interface IVoiceSessionService
{
    Task<VoiceSessionResponse> CreateSessionAsync(
        string userId,
        bool isParent,
        bool isChild,
        VoiceSessionRequest request,
        CancellationToken cancellationToken = default);

    Task<VoiceSession?> GetAuthorizedSessionAsync(
        string sessionId,
        string? authenticatedUserId,
        bool isServiceCall,
        CancellationToken cancellationToken = default);

    Task<bool> RecordEventAsync(
        VoiceSession session,
        VoiceEventRequest request,
        CancellationToken cancellationToken = default);

    Task<VoiceSession> EndSessionAsync(
        VoiceSession session,
        VoiceSessionEndRequest request,
        CancellationToken cancellationToken = default);
}

public class VoiceSessionService(
    ApplicationDbContext db,
    ILiveKitTokenService tokenService,
    IMindCareContextService? contextService = null) : IVoiceSessionService
{
    public async Task<VoiceSessionResponse> CreateSessionAsync(
        string userId,
        bool isParent,
        bool isChild,
        VoiceSessionRequest request,
        CancellationToken cancellationToken = default)
    {
        if (!VoiceModes.All.Contains(request.VoiceMode))
        {
            throw new ArgumentException("Invalid voice mode. Allowed: ChildBuddy, ParentBuddy.");
        }

        if (!VoiceLanguages.All.Contains(request.PreferredLanguage))
        {
            throw new ArgumentException("Invalid preferred language. Allowed: English, Hindi, Hinglish.");
        }

        if (request.VoiceMode == VoiceModes.ChildBuddy && !isChild)
        {
            throw new UnauthorizedAccessException("Only Child accounts can start a ChildBuddy voice session.");
        }

        if (request.VoiceMode == VoiceModes.ParentBuddy && !isParent)
        {
            throw new UnauthorizedAccessException("Only Parent accounts can start a ParentBuddy voice session.");
        }

        int? resolvedChildProfileId = null;
        if (isChild)
        {
            var childProfile = await db.ChildProfiles
                .AsNoTracking()
                .FirstOrDefaultAsync(c => c.ChildUserId == userId, cancellationToken)
                ?? throw new UnauthorizedAccessException("Child profile not found for authenticated user.");
            resolvedChildProfileId = childProfile.Id;
        }
        else if (isParent && request.ChildProfileId.HasValue)
        {
            var ownsChild = await db.ChildProfiles
                .AsNoTracking()
                .AnyAsync(c => c.Id == request.ChildProfileId.Value && c.ParentUserId == userId, cancellationToken);
            if (!ownsChild)
            {
                throw new UnauthorizedAccessException("Selected child profile is not owned by this parent.");
            }
            resolvedChildProfileId = request.ChildProfileId.Value;
        }

        var activeSessions = await db.VoiceSessions
            .Where(s => s.UserId == userId && s.Status == VoiceSessionStatuses.Active)
            .ToListAsync(cancellationToken);
        if (activeSessions.Count > 0)
        {
            var reqConvId = request.ConversationId?.Trim();
            var canSupersede = !string.IsNullOrWhiteSpace(reqConvId) &&
                               activeSessions.All(s => string.Equals(s.ConversationId, reqConvId, StringComparison.Ordinal));
            if (!canSupersede)
            {
                throw new VoiceSessionConflictException("An active voice session is already in progress. Please end it before starting a new one.");
            }
            var endedAt = DateTime.UtcNow;
            foreach (var old in activeSessions)
            {
                old.Status = VoiceSessionStatuses.Completed;
                old.EndedAt = endedAt;
                old.DurationSeconds = (int)Math.Max(0, (endedAt - old.StartedAt).TotalSeconds);
            }
            await db.SaveChangesAsync(cancellationToken);
        }

        var sessionId = Convert.ToHexString(RandomNumberGenerator.GetBytes(16)).ToLowerInvariant();
        var role = isParent ? "Parent" : "Child";
        string? resolvedExistingConvId = contextService is not null
            ? await contextService.ResolveActiveConversationIdAsync(userId, role, request.ConversationId, cancellationToken)
            : (!string.IsNullOrWhiteSpace(request.ConversationId) && !string.Equals(request.ConversationId.Trim(), "default", StringComparison.OrdinalIgnoreCase)
                ? request.ConversationId.Trim()
                : null);

        var conversationId = resolvedExistingConvId
            ?? (isParent ? $"pconv-{Guid.NewGuid():N}" : $"conv-{Guid.NewGuid():N}");

        // Restore active child from existing durable logical conversation when parent didn't pass an explicit override
        if (isParent && !resolvedChildProfileId.HasValue && contextService is not null)
        {
            var existingCtx = await contextService.ResolveContextAsync(
                userId, role, conversationId, null, "voice_session_init", cancellationToken);
            if (existingCtx.ChildProfileId.HasValue && existingCtx.AuthorizedChildIds.Contains(existingCtx.ChildProfileId.Value))
            {
                resolvedChildProfileId = existingCtx.ChildProfileId.Value;
            }
        }

        var roomName = $"mc-voice-{sessionId[..16]}";
        var participantIdentity = $"{(isParent ? "parent" : "child")}-{sessionId[..8]}";

        var (token, expiresAt, liveKitUrl) = tokenService.GenerateParticipantToken(
            sessionId,
            roomName,
            participantIdentity,
            request.VoiceMode,
            userId,
            resolvedChildProfileId,
            conversationId);

        var now = DateTime.UtcNow;
        var entity = new VoiceSession
        {
            SessionId = sessionId,
            UserId = userId,
            ChildProfileId = resolvedChildProfileId,
            VoiceMode = request.VoiceMode,
            PreferredLanguage = request.PreferredLanguage,
            ConversationId = conversationId,
            LiveKitRoomName = roomName,
            Status = VoiceSessionStatuses.Active,
            StartedAt = now,
            CreatedAt = now
        };

        db.VoiceSessions.Add(entity);
        await db.SaveChangesAsync(cancellationToken);

        // Persist initial logical conversation context binding so voice & text share exact child/conversation identity immediately
        if (contextService is not null)
        {
            var resolved = await contextService.ResolveContextAsync(
                userId, role, conversationId, resolvedChildProfileId, "voice_session_init", cancellationToken);
            if (resolved.ConversationContext is not null)
            {
                await contextService.SaveConversationContextAsync(
                    userId, role, conversationId, resolved.ConversationContext, cancellationToken);
            }
        }

        return new VoiceSessionResponse
        {
            SessionId = entity.SessionId,
            ConversationId = entity.ConversationId,
            LiveKitUrl = liveKitUrl,
            RoomName = entity.LiveKitRoomName,
            Token = token,
            ExpiresAt = expiresAt,
            VoiceMode = entity.VoiceMode,
            PreferredLanguage = entity.PreferredLanguage,
            Status = entity.Status
        };
    }

    public async Task<VoiceSession?> GetAuthorizedSessionAsync(
        string sessionId,
        string? authenticatedUserId,
        bool isServiceCall,
        CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(sessionId)) return null;

        var session = await db.VoiceSessions
            .FirstOrDefaultAsync(s => s.SessionId == sessionId.Trim(), cancellationToken);

        if (session is null) return null;

        if (!isServiceCall && session.UserId != authenticatedUserId)
        {
            return null;
        }

        return session;
    }

    public async Task<bool> RecordEventAsync(
        VoiceSession session,
        VoiceEventRequest request,
        CancellationToken cancellationToken = default)
    {
        if (!VoiceEventTypes.All.Contains(request.EventType))
        {
            throw new ArgumentException("Unsupported voice event type.");
        }

        db.VoiceSessionEvents.Add(new VoiceSessionEvent
        {
            VoiceSessionId = session.Id,
            EventType = request.EventType,
            Metadata = string.IsNullOrWhiteSpace(request.Metadata)
                ? null
                : request.Metadata.Trim()[..Math.Min(500, request.Metadata.Trim().Length)],
            OccurredAt = DateTime.UtcNow
        });

        await db.SaveChangesAsync(cancellationToken);
        return true;
    }

    public async Task<VoiceSession> EndSessionAsync(
        VoiceSession session,
        VoiceSessionEndRequest request,
        CancellationToken cancellationToken = default)
    {
        if (!VoiceSessionStatuses.Endable.Contains(request.Status))
        {
            throw new ArgumentException("Invalid end status. Allowed: Completed, Interrupted, Failed.");
        }

        var now = DateTime.UtcNow;
        session.Status = request.Status;
        session.EndedAt = now;
        session.DurationSeconds = request.DurationSeconds ?? Math.Max(0, (int)(now - session.StartedAt).TotalSeconds);
        if (!string.IsNullOrWhiteSpace(request.Metadata))
        {
            session.MetadataJson = request.Metadata.Trim()[..Math.Min(1000, request.Metadata.Trim().Length)];
        }

        await db.SaveChangesAsync(cancellationToken);
        return session;
    }
}
