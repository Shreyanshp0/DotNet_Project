using System.Security.Cryptography;
using System.Text;
using DotNet_Project.Configuration;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services;
using DotNet_Project.Services.Capabilities;
using DotNet_Project.Services.Voice;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;

namespace DotNet_Project.Controllers;

/// <summary>
/// H5/H8 Global Buddy orchestration controller.
/// Connects text/voice interactions + sanitized page context to Python MainAIAgent/WorkerOrchestrator
/// and MindCareContextService while preserving ChatMessages / ParentChatMessages persistence and role isolation.
/// </summary>
[ApiController]
[Authorize(Roles = "Parent,Child")]
[Route("api/worker/buddy")]
public class WorkerBuddyController(
    ApplicationDbContext db,
    UserManager<ApplicationUser> userManager,
    IWorkerAgentClient workerClient,
    IChatService chatService,
    IParentBuddyService parentBuddyService,
    IMindCareContextService contextService,
    IVoiceSessionService sessionService,
    IOptions<LiveKitOptions> liveKitOptions,
    IConfiguration configuration,
    IWorkerExecutionTokenService? executionTokenService = null,
    ILogger<WorkerBuddyController>? logger = null) : ControllerBase
{
    private static readonly HashSet<string> ChildAllowedNavRoutes = new(StringComparer.OrdinalIgnoreCase)
    {
        "/Child/Index", "/Child/Journal", "/Child/Mood", "/Child/MoodCheckIn",
        "/Child/Insights", "/Child/DailyInsights", "/Child/Relaxation",
        "/Assessment/Index", "/Child/Buddy", "/Child/VoiceBuddy", "/Home/Demo"
    };

    private static readonly HashSet<string> ParentAllowedNavRoutes = new(StringComparer.OrdinalIgnoreCase)
    {
        "/Parent/Index", "/Parent/WeeklyInsights", "/Parent/DailyWellbeingSummary",
        "/Parent/Report", "/Parent/History", "/Parent/Buddy", "/Parent/VoiceBuddy",
        "/Parent/ChildDetails", "/Parent/DailyActivity", "/Home/Demo"
    };

    private static string? ValidateApprovedNavigationRoute(
        string? route,
        string role,
        IReadOnlyCollection<int>? authorizedChildIds = null)
    {
        if (string.IsNullOrWhiteSpace(route)) return null;
        var trimmed = route.Trim();
        if (trimmed.StartsWith("//", StringComparison.Ordinal) || trimmed.Contains('\\') || trimmed.Contains(':'))
            return null;

        var qIdx = trimmed.IndexOf('?');
        var path = qIdx >= 0 ? trimmed[..qIdx] : trimmed;
        var allowed = role == "Parent" ? ParentAllowedNavRoutes : ChildAllowedNavRoutes;
        if (!allowed.Contains(path)) return null;

        if (qIdx >= 0 && authorizedChildIds is not null)
        {
            var query = Microsoft.AspNetCore.WebUtilities.QueryHelpers.ParseQuery(trimmed[qIdx..]);
            if (query.TryGetValue("childId", out var childIdVal))
            {
                if (!int.TryParse(childIdVal.ToString(), out var parsedChildId) || !authorizedChildIds.Contains(parsedChildId))
                {
                    return null;
                }
            }
        }

        return trimmed;
    }

    private static readonly HashSet<string> BlockedUnsavedKeys = new(StringComparer.OrdinalIgnoreCase)
    {
        "__RequestVerificationToken", "password", "confirmPassword", "token", "serviceToken", "secret"
    };

    [HttpGet("active-conversation")]
    public async Task<IActionResult> GetActiveConversation(CancellationToken cancellationToken)
    {
        var (userId, role, childProfileId, _) = await ResolveIdentityAsync(null, cancellationToken);
        if (string.IsNullOrEmpty(userId) || role is null) return Forbid();

        var conversationId = await contextService.ResolveActiveConversationIdAsync(
            userId, role, null, cancellationToken);

        if (string.IsNullOrWhiteSpace(conversationId))
        {
            return Ok(new { hasActive = false });
        }

        var activeVoice = await db.VoiceSessions
            .AsNoTracking()
            .Where(s => s.UserId == userId && s.Status == "Active" && s.EndedAt == null && s.ConversationId == conversationId)
            .OrderByDescending(s => s.StartedAt)
            .Select(s => new { s.SessionId, s.ConversationId, s.ChildProfileId })
            .FirstOrDefaultAsync(cancellationToken);

        var resolved = await contextService.ResolveContextAsync(
            userId, role, conversationId, activeVoice?.ChildProfileId, "active_conversation", cancellationToken);
        if (resolved.ConversationContext?.IsEnded == true)
        {
            return Ok(new { hasActive = false });
        }

        var messages = new List<object>();
        if (role == "Child" && childProfileId.HasValue)
        {
            messages = await db.ChatMessages
                .AsNoTracking()
                .Where(m => m.ChildProfileId == childProfileId.Value && m.ConversationId == conversationId)
                .OrderBy(m => m.CreatedAt)
                .Select(m => (object)new { sender = m.Sender, message = m.Message, createdAt = m.CreatedAt })
                .ToListAsync(cancellationToken);
        }
        else if (role == "Parent")
        {
            messages = await db.ParentChatMessages
                .AsNoTracking()
                .Where(m => m.ParentUserId == userId && m.ConversationId == conversationId)
                .OrderBy(m => m.CreatedAt)
                .Select(m => (object)new { sender = m.Sender, message = m.Message, createdAt = m.CreatedAt })
                .ToListAsync(cancellationToken);
        }

        return Ok(new
        {
            hasActive = true,
            conversationId,
            childProfileId = resolved.ChildProfileId ?? activeVoice?.ChildProfileId ?? childProfileId,
            activeChildName = resolved.ConversationContext?.ActiveChildName,
            lastNavigatedRoute = resolved.ConversationContext?.LastNavigatedRoute,
            activeVoiceSessionId = activeVoice?.SessionId,
            messages
        });
    }

    [HttpPost("end-conversation")]
    [ValidateAntiForgeryToken]
    public async Task<IActionResult> EndConversation(
        [FromBody] WorkerEndConversationRequest? request,
        CancellationToken cancellationToken)
    {
        var (userId, role, _, _) = await ResolveIdentityAsync(null, cancellationToken);
        if (string.IsNullOrEmpty(userId) || role is null) return Forbid();

        var now = DateTime.UtcNow;
        var activeSessions = await db.VoiceSessions
            .Where(s => s.UserId == userId && s.Status == "Active" && s.EndedAt == null)
            .ToListAsync(cancellationToken);

        foreach (var s in activeSessions)
        {
            if (string.IsNullOrWhiteSpace(request?.ConversationId) ||
                string.Equals(s.ConversationId, request.ConversationId, StringComparison.Ordinal) ||
                string.Equals(s.SessionId, request.SessionId, StringComparison.Ordinal))
            {
                s.Status = "Completed";
                s.EndedAt = now;
                s.DurationSeconds = (int)Math.Max(0, (now - s.StartedAt).TotalSeconds);
            }
        }
        await db.SaveChangesAsync(cancellationToken);
        await contextService.ClearConversationContextAsync(userId, request?.ConversationId, cancellationToken);

        var prefix = role == "Parent" ? "pconv" : "conv";
        return Ok(new { ended = true, nextConversationId = $"{prefix}-{Guid.NewGuid():N}" });
    }

    [AllowAnonymous]
    [HttpGet("context")]
    public async Task<IActionResult> GetContext(
        [FromQuery] string? conversationId = null,
        [FromQuery] string? sessionId = null,
        [FromQuery] int? childProfileId = null,
        CancellationToken cancellationToken = default)
    {
        var (userId, role, authSource, resolvedConvId, resolvedChildId, failure) =
            await ResolveContextCallerAsync(sessionId, conversationId, childProfileId, cancellationToken);
        if (failure is not null) return failure;

        var ctx = await contextService.ResolveContextAsync(
            userId!, role!, resolvedConvId, resolvedChildId, authSource!, cancellationToken);
        return Ok(ctx);
    }

    [AllowAnonymous]
    [HttpPost("context")]
    public async Task<IActionResult> SaveContext(
        [FromBody] ConversationContextDto request,
        [FromQuery] string? sessionId = null,
        CancellationToken cancellationToken = default)
    {
        if (request is null || string.IsNullOrWhiteSpace(request.ConversationId))
        {
            return BadRequest(ApiErrorResponse.WithError("ConversationId is required."));
        }

        var (userId, role, _, _, _, failure) =
            await ResolveContextCallerAsync(sessionId, request.ConversationId, request.ActiveChildProfileId, cancellationToken);
        if (failure is not null) return failure;

        await contextService.SaveConversationContextAsync(userId!, role!, request.ConversationId, request, cancellationToken);
        return Ok(new { saved = true });
    }

    [HttpPost("turn")]
    [ValidateAntiForgeryToken]
    public async Task<IActionResult> Turn(
        [FromBody] WorkerBuddyTurnRequest request,
        CancellationToken cancellationToken)
    {
        if (string.IsNullOrWhiteSpace(request?.Message) || request.Message.Length > 500)
        {
            return BadRequest(ApiErrorResponse.WithError("Message must be between 1 and 500 characters."));
        }

        var (userId, role, childProfileId, authorizedChildIds) = await ResolveIdentityAsync(request.ChildProfileId, cancellationToken);
        if (string.IsNullOrEmpty(userId) || role is null) return Forbid();

        var trimmedMsg = request.Message.Trim();
        var prefix = role == "Parent" ? "pconv" : "conv";
        var requestedConvId = !string.IsNullOrWhiteSpace(request.ConversationId) &&
                              !string.Equals(request.ConversationId.Trim(), "default", StringComparison.OrdinalIgnoreCase)
            ? request.ConversationId.Trim()
            : null;

        var resolvedConvId = await contextService.ResolveActiveConversationIdAsync(
            userId, role, requestedConvId, cancellationToken);
        var convId = resolvedConvId ?? $"{prefix}-{Guid.NewGuid():N}";

        var resolved = await contextService.ResolveContextAsync(
            userId, role, convId, request.ChildProfileId, "asp_net_identity", cancellationToken);

        // If the logical conversation was already ended, isolate into a brand-new conversation identity.
        if (resolved.ConversationContext?.IsEnded == true)
        {
            convId = $"{prefix}-{Guid.NewGuid():N}";
            resolved = await contextService.ResolveContextAsync(
                userId, role, convId, request.ChildProfileId, "asp_net_identity", cancellationToken);
        }

        var correlationId = $"corr-{Guid.NewGuid():N}"[..16];
        var effectiveChildId = resolved.ChildProfileId ?? childProfileId;

        if (role == "Parent" && WorkerRequestRouter.IsParentAdviceRequest(trimmedMsg))
        {
            var advice = await parentBuddyService.SendMessageAsync(userId, trimmedMsg, convId, effectiveChildId);
            return Ok(new WorkerBuddyTurnResponse
            {
                ConversationId = advice.ConversationId,
                TaskId = $"chat-{Guid.NewGuid():N}"[..13],
                TaskStatus = "completed",
                HandledByWorker = false,
                RoutingCategory = WorkerRoutingCategories.OrdinaryConversation,
                RoutingStatus = WorkerRoutingStatuses.OrdinaryChat,
                CorrelationId = correlationId,
                Reply = advice.BuddyReply?.Message ?? string.Empty
            });
        }

        var executionToken = executionTokenService?.IssueToken(
            userId, role, convId, effectiveChildId, resolved.AuthorizedChildIds);

        var sanitizedContext = SanitizePageContext(request.PageContext, role);
        var (available, workerRes) = await workerClient.TurnWithContextAsync(
            userId, role, effectiveChildId, resolved.AuthorizedChildIds,
            convId, trimmedMsg, sanitizedContext, resolved, executionToken, correlationId, cancellationToken);

        if (available && workerRes is not null)
        {
            workerRes.ConversationId = convId;
            workerRes.CorrelationId = string.IsNullOrWhiteSpace(workerRes.CorrelationId) ? correlationId : workerRes.CorrelationId;
            workerRes.NavigationRoute = ValidateApprovedNavigationRoute(workerRes.NavigationRoute, role, resolved.AuthorizedChildIds);
            if (workerRes.NavigationMetadata is not null)
            {
                var validatedMetaRoute = ValidateApprovedNavigationRoute(workerRes.NavigationMetadata.Route, role, resolved.AuthorizedChildIds);
                if (validatedMetaRoute is null)
                {
                    workerRes.NavigationMetadata = null;
                }
                else
                {
                    workerRes.NavigationMetadata.Route = validatedMetaRoute;
                }
            }

            if (workerRes.HandledByWorker)
            {
                if (workerRes.UpdatedContext is not null)
                {
                    workerRes.UpdatedContext.ConversationId = convId;
                    await contextService.SaveConversationContextAsync(userId, role, convId, workerRes.UpdatedContext, cancellationToken);
                }

                await PersistConversationTurnAsync(role, userId, effectiveChildId, convId, trimmedMsg, workerRes.Reply, cancellationToken);
                LogTurnDiagnostics(correlationId, convId, "text", role, workerRes.UpdatedContext?.ActiveChildProfileId ?? effectiveChildId, workerRes);
                return Ok(workerRes);
            }

            // Do not silently fall back to legacy chat when an application-specific or unsupported request reached the worker
            var reportedCategory = !string.IsNullOrWhiteSpace(workerRes.RoutingCategory) &&
                                   !string.Equals(workerRes.RoutingCategory, WorkerRoutingCategories.OrdinaryConversation, StringComparison.OrdinalIgnoreCase)
                ? workerRes.RoutingCategory
                : WorkerRequestRouter.ClassifyFallbackCategory(trimmedMsg, role, resolved.ConversationContext);

            if (string.Equals(reportedCategory, WorkerRoutingCategories.ApplicationSpecific, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(reportedCategory, WorkerRoutingCategories.Unsupported, StringComparison.OrdinalIgnoreCase))
            {
                var appFailure = new WorkerBuddyTurnResponse
                {
                    ConversationId = convId,
                    TaskId = string.IsNullOrWhiteSpace(workerRes.TaskId) ? $"err-{Guid.NewGuid():N}"[..12] : workerRes.TaskId,
                    TaskStatus = "failed",
                    HandledByWorker = true,
                    RoutingCategory = reportedCategory,
                    RoutingStatus = WorkerRoutingStatuses.ExecutionFailed,
                    CorrelationId = correlationId,
                    Errors = workerRes.Errors.Count > 0 ? workerRes.Errors : ["WORKER_EXECUTION_FAILED"],
                    Reply = !string.IsNullOrWhiteSpace(workerRes.Reply)
                        ? workerRes.Reply
                        : "I couldn't complete that MindCare data request right now. Please try again shortly."
                };
                LogTurnDiagnostics(correlationId, convId, "text", role, effectiveChildId, appFailure);
                return StatusCode(StatusCodes.Status503ServiceUnavailable, appFailure);
            }
        }
        else
        {
            var fallbackCategory = WorkerRequestRouter.ClassifyFallbackCategory(trimmedMsg, role, resolved.ConversationContext);
            if (string.Equals(fallbackCategory, WorkerRoutingCategories.ApplicationSpecific, StringComparison.OrdinalIgnoreCase))
            {
                var unavailableRes = new WorkerBuddyTurnResponse
                {
                    ConversationId = convId,
                    TaskId = $"unavail-{Guid.NewGuid():N}"[..14],
                    TaskStatus = "failed",
                    HandledByWorker = true,
                    RoutingCategory = WorkerRoutingCategories.ApplicationSpecific,
                    RoutingStatus = WorkerRoutingStatuses.WorkerUnavailable,
                    CorrelationId = correlationId,
                    Errors = ["WORKER_UNAVAILABLE"],
                    Reply = "I can't retrieve MindCare reports, assessment history, mood data, or perform page navigation right now because the MindCare assistant worker service is unavailable. Please try again in a moment."
                };
                LogTurnDiagnostics(correlationId, convId, "text", role, effectiveChildId, unavailableRes);
                return StatusCode(StatusCodes.Status503ServiceUnavailable, unavailableRes);
            }
        }

        // Ordinary supportive conversation & legacy safeguarding path
        if (role == "Child" && childProfileId.HasValue)
        {
            var chatRes = await chatService.SendMessageAsync(childProfileId.Value, trimmedMsg, convId);
            var childFallback = new WorkerBuddyTurnResponse
            {
                ConversationId = chatRes.ConversationId,
                TaskId = $"chat-{Guid.NewGuid():N}"[..13],
                TaskStatus = "completed",
                HandledByWorker = false,
                RoutingCategory = workerRes?.RoutingCategory ?? WorkerRoutingCategories.OrdinaryConversation,
                RoutingStatus = WorkerRoutingStatuses.OrdinaryChat,
                CorrelationId = correlationId,
                Reply = chatRes.BuddyReply?.Message ?? string.Empty
            };
            LogTurnDiagnostics(correlationId, chatRes.ConversationId, "text", role, childProfileId, childFallback);
            return Ok(childFallback);
        }

        if (role == "Parent")
        {
            var parentRes = await parentBuddyService.SendMessageAsync(userId, trimmedMsg, convId, effectiveChildId);
            var parentFallback = new WorkerBuddyTurnResponse
            {
                ConversationId = parentRes.ConversationId,
                TaskId = $"chat-{Guid.NewGuid():N}"[..13],
                TaskStatus = "completed",
                HandledByWorker = false,
                RoutingCategory = workerRes?.RoutingCategory ?? WorkerRoutingCategories.OrdinaryConversation,
                RoutingStatus = WorkerRoutingStatuses.OrdinaryChat,
                CorrelationId = correlationId,
                Reply = parentRes.BuddyReply?.Message ?? string.Empty
            };
            LogTurnDiagnostics(correlationId, parentRes.ConversationId, "text", role, effectiveChildId, parentFallback);
            return Ok(parentFallback);
        }

        return Forbid();
    }

    [HttpPost("confirm-navigation")]
    [ValidateAntiForgeryToken]
    public async Task<IActionResult> ConfirmNavigation(
        [FromBody] WorkerNavigationConfirmRequest request,
        CancellationToken cancellationToken)
    {
        if (request is null || string.IsNullOrWhiteSpace(request.Route))
        {
            return BadRequest(ApiErrorResponse.WithError("Route is required."));
        }

        var (userId, role, defaultChildId, authorizedChildIds) = await ResolveIdentityAsync(null, cancellationToken);
        if (string.IsNullOrEmpty(userId) || role is null) return Forbid();

        var validatedRoute = ValidateApprovedNavigationRoute(request.Route, role, authorizedChildIds);
        if (validatedRoute is null)
        {
            logger?.LogWarning(
                "WorkerNavigationRejected Role={Role} Route={Route} CorrelationId={CorrelationId}",
                role, request.Route, request.CorrelationId);
            return BadRequest(ApiErrorResponse.WithError("Navigation target is not approved for this role or child."));
        }

        var convId = await contextService.ResolveActiveConversationIdAsync(
            userId, role, request.ConversationId, cancellationToken);

        int? resolvedChildId = defaultChildId;
        var qIdx = validatedRoute.IndexOf('?');
        if (qIdx >= 0)
        {
            var query = Microsoft.AspNetCore.WebUtilities.QueryHelpers.ParseQuery(validatedRoute[qIdx..]);
            if (query.TryGetValue("childId", out var childIdVal) && int.TryParse(childIdVal.ToString(), out var qChildId))
            {
                resolvedChildId = qChildId;
            }
        }

        if (!string.IsNullOrWhiteSpace(convId))
        {
            var resolved = await contextService.ResolveContextAsync(
                userId, role, convId, resolvedChildId, "navigation_confirm", cancellationToken);
            if (resolved.ConversationContext is not null && !resolved.ConversationContext.IsEnded)
            {
                resolved.ConversationContext.LastNavigatedRoute = validatedRoute;
                resolved.ConversationContext.LastRouteKey = request.RouteKey ?? resolved.ConversationContext.LastRouteKey;
                resolved.ConversationContext.NavigationConfirmedAtUtc = DateTime.UtcNow.ToString("O");
                await contextService.SaveConversationContextAsync(
                    userId, role, convId, resolved.ConversationContext, cancellationToken);
            }
        }

        logger?.LogInformation(
            "WorkerNavigationConfirmed CorrelationId={CorrelationId} ConversationId={ConversationId} Role={Role} ChildProfileId={ChildProfileId} Route={Route} RouteKey={RouteKey}",
            request.CorrelationId, convId, role, resolvedChildId, validatedRoute, request.RouteKey);

        return Ok(new
        {
            confirmed = true,
            conversationId = convId,
            route = validatedRoute,
            routeKey = request.RouteKey,
            childProfileId = resolvedChildId,
            confirmationMessage = $"Navigated to {validatedRoute}."
        });
    }

    private void LogTurnDiagnostics(
        string correlationId,
        string conversationId,
        string inputSource,
        string role,
        int? childProfileId,
        WorkerBuddyTurnResponse response)
    {
        var caps = response.EvidenceUsed.Count > 0
            ? string.Join(",", response.EvidenceUsed.Select(e => e.CapabilityId))
            : "none";
        var states = response.EvidenceUsed.Count > 0
            ? string.Join(",", response.EvidenceUsed.Select(e => e.ResultState))
            : "none";

        logger?.LogInformation(
            "WorkerBuddyTurn CorrelationId={CorrelationId} RequestId={RequestId} ConversationId={ConversationId} Source={InputSource} Role={Role} ChildProfileId={ChildProfileId} RoutingCategory={RoutingCategory} RoutingStatus={RoutingStatus} TaskStatus={TaskStatus} Capabilities={Capabilities} ResultStates={ResultStates} NavigationRoute={NavigationRoute}",
            correlationId,
            response.TaskId,
            conversationId,
            inputSource,
            role,
            childProfileId,
            response.RoutingCategory,
            response.RoutingStatus,
            response.TaskStatus,
            caps,
            states,
            response.NavigationRoute);
    }

    [HttpPost("resume-info")]
    [ValidateAntiForgeryToken]
    public async Task<IActionResult> ResumeInfo(
        [FromBody] WorkerBuddyResumeInfoRequest request,
        CancellationToken cancellationToken)
    {
        if (string.IsNullOrWhiteSpace(request.TaskId))
        {
            return BadRequest(ApiErrorResponse.WithError("TaskId is required."));
        }

        var (userId, role, childProfileId, authorizedChildIds) = await ResolveIdentityAsync(null, cancellationToken);
        if (string.IsNullOrEmpty(userId) || role is null) return Forbid();

        var (available, res, code) = await workerClient.ResumeInfoAsync(
            request.TaskId, userId, role, childProfileId, authorizedChildIds, request.ProvidedParams, cancellationToken);

        if (!available || res is null)
        {
            return StatusCode(code == 403 ? 403 : 503, ApiErrorResponse.WithError("Unable to resume workflow right now."));
        }

        res.ConversationId = request.ConversationId ?? string.Empty;
        res.NavigationRoute = ValidateApprovedNavigationRoute(res.NavigationRoute, role);
        if (!string.IsNullOrWhiteSpace(res.ConversationId) && !string.IsNullOrWhiteSpace(res.Reply))
        {
            await PersistBotMessageAsync(role, userId, childProfileId, res.ConversationId, res.Reply, cancellationToken);
        }
        return Ok(res);
    }

    [HttpPost("resume-approval")]
    [ValidateAntiForgeryToken]
    public async Task<IActionResult> ResumeApproval(
        [FromBody] WorkerBuddyResumeApprovalRequest request,
        CancellationToken cancellationToken)
    {
        if (string.IsNullOrWhiteSpace(request.TaskId))
        {
            return BadRequest(ApiErrorResponse.WithError("TaskId is required."));
        }

        var (userId, role, childProfileId, authorizedChildIds) = await ResolveIdentityAsync(null, cancellationToken);
        if (string.IsNullOrEmpty(userId) || role is null) return Forbid();

        var (available, res, code) = await workerClient.ResumeApprovalAsync(
            request.TaskId, userId, role, childProfileId, authorizedChildIds,
            request.Approved, request.ConfirmationToken, request.Reason, cancellationToken);

        if (!available || res is null)
        {
            return StatusCode(code == 403 ? 403 : 503, ApiErrorResponse.WithError("Unable to resume approval workflow right now."));
        }

        res.ConversationId = request.ConversationId ?? string.Empty;
        res.NavigationRoute = ValidateApprovedNavigationRoute(res.NavigationRoute, role);
        if (!string.IsNullOrWhiteSpace(res.ConversationId) && !string.IsNullOrWhiteSpace(res.Reply))
        {
            await PersistBotMessageAsync(role, userId, childProfileId, res.ConversationId, res.Reply, cancellationToken);
        }
        return Ok(res);
    }

    [HttpPost("cancel")]
    [ValidateAntiForgeryToken]
    public async Task<IActionResult> Cancel(
        [FromBody] WorkerBuddyCancelRequest request,
        CancellationToken cancellationToken)
    {
        if (string.IsNullOrWhiteSpace(request.TaskId))
        {
            return BadRequest(ApiErrorResponse.WithError("TaskId is required."));
        }

        var (userId, role, childProfileId, authorizedChildIds) = await ResolveIdentityAsync(null, cancellationToken);
        if (string.IsNullOrEmpty(userId) || role is null) return Forbid();

        var (available, res, code) = await workerClient.CancelAsync(
            request.TaskId, userId, role, childProfileId, authorizedChildIds, cancellationToken);

        if (!available || res is null)
        {
            return StatusCode(code == 403 ? 403 : 503, ApiErrorResponse.WithError("Unable to cancel workflow right now."));
        }

        return Ok(res);
    }

    private async Task<(string UserId, string? Role, int? ChildProfileId, List<int> AuthorizedChildIds)> ResolveIdentityAsync(
        int? requestedChildId,
        CancellationToken cancellationToken)
    {
        var userId = userManager.GetUserId(User) ?? string.Empty;
        if (string.IsNullOrEmpty(userId)) return (string.Empty, null, null, []);

        if (User.IsInRole("Child"))
        {
            var cpId = await db.ChildProfiles
                .AsNoTracking()
                .Where(c => c.ChildUserId == userId)
                .Select(c => (int?)c.Id)
                .FirstOrDefaultAsync(cancellationToken);
            return (userId, "Child", cpId, cpId.HasValue ? [cpId.Value] : []);
        }

        if (User.IsInRole("Parent"))
        {
            var ownedIds = await db.ChildProfiles
                .AsNoTracking()
                .Where(c => c.ParentUserId == userId)
                .Select(c => c.Id)
                .ToListAsync(cancellationToken);

            var selected = requestedChildId.HasValue && ownedIds.Contains(requestedChildId.Value)
                ? requestedChildId
                : ownedIds.FirstOrDefault();

            return (userId, "Parent", selected > 0 ? selected : null, ownedIds);
        }

        return (userId, null, null, []);
    }

    private static WorkerPageContextDto? SanitizePageContext(WorkerPageContextDto? raw, string role)
    {
        if (raw is null) return null;

        var cleanUnsaved = new Dictionary<string, string?>();
        foreach (var kv in raw.UnsavedValues.Take(10))
        {
            if (BlockedUnsavedKeys.Contains(kv.Key)) continue;
            if (role == "Parent" && kv.Key.Contains("journal", StringComparison.OrdinalIgnoreCase)) continue;
            cleanUnsaved[kv.Key] = kv.Value is { Length: > 500 } ? kv.Value[..500] : kv.Value;
        }

        return new WorkerPageContextDto
        {
            RouteKey = raw.RouteKey,
            PageTitle = raw.PageTitle,
            Feature = raw.Feature,
            AvailableActions = raw.AvailableActions.Take(12).ToList(),
            Fields = raw.Fields.Take(12).ToList(),
            SelectedRecordId = raw.SelectedRecordId,
            UnsavedValues = cleanUnsaved
        };
    }

    private async Task PersistConversationTurnAsync(
        string role,
        string userId,
        int? childProfileId,
        string conversationId,
        string userMessage,
        string botReply,
        CancellationToken cancellationToken)
    {
        var now = DateTime.UtcNow;
        if (role == "Child" && childProfileId.HasValue)
        {
            db.ChatMessages.Add(new ChatMessage
            {
                ChildProfileId = childProfileId.Value,
                ConversationId = conversationId,
                Sender = "child",
                Message = userMessage,
                CreatedAt = now
            });
            db.ChatMessages.Add(new ChatMessage
            {
                ChildProfileId = childProfileId.Value,
                ConversationId = conversationId,
                Sender = "buddy",
                Message = botReply,
                CreatedAt = now.AddMilliseconds(10)
            });
            await db.SaveChangesAsync(cancellationToken);
        }
        else if (role == "Parent")
        {
            db.ParentChatMessages.Add(new ParentChatMessage
            {
                ParentUserId = userId,
                ConversationId = conversationId,
                Sender = "parent",
                Message = userMessage,
                CreatedAt = now
            });
            db.ParentChatMessages.Add(new ParentChatMessage
            {
                ParentUserId = userId,
                ConversationId = conversationId,
                Sender = "buddy",
                Message = botReply,
                CreatedAt = now.AddMilliseconds(10)
            });
            await db.SaveChangesAsync(cancellationToken);
        }
    }

    private async Task PersistBotMessageAsync(
        string role,
        string userId,
        int? childProfileId,
        string conversationId,
        string botReply,
        CancellationToken cancellationToken)
    {
        if (role == "Child" && childProfileId.HasValue)
        {
            db.ChatMessages.Add(new ChatMessage
            {
                ChildProfileId = childProfileId.Value,
                ConversationId = conversationId,
                Sender = "buddy",
                Message = botReply,
                CreatedAt = DateTime.UtcNow
            });
            await db.SaveChangesAsync(cancellationToken);
        }
        else if (role == "Parent")
        {
            db.ParentChatMessages.Add(new ParentChatMessage
            {
                ParentUserId = userId,
                ConversationId = conversationId,
                Sender = "buddy",
                Message = botReply,
                CreatedAt = DateTime.UtcNow
            });
            await db.SaveChangesAsync(cancellationToken);
        }
    }

    private async Task<(string? UserId, string? Role, string? AuthSource, string? ConversationId, int? ChildId, IActionResult? Failure)> ResolveContextCallerAsync(
        string? sessionId,
        string? conversationId,
        int? childProfileId,
        CancellationToken cancellationToken)
    {
        if (Request.Headers.TryGetValue("X-MindCare-Service-Token", out var providedToken))
        {
            var expected = !string.IsNullOrWhiteSpace(liveKitOptions.Value.ServiceToken)
                ? liveKitOptions.Value.ServiceToken
                : configuration["MINDCARE_SERVICE_TOKEN"];

            if (string.IsNullOrWhiteSpace(expected) ||
                !CryptographicOperations.FixedTimeEquals(
                    Encoding.UTF8.GetBytes(providedToken.ToString()),
                    Encoding.UTF8.GetBytes(expected)))
            {
                return (null, null, null, null, null, Unauthorized(ApiErrorResponse.WithError("Invalid service token.")));
            }

            if (string.IsNullOrWhiteSpace(sessionId))
            {
                if (Request.Headers.TryGetValue("X-MindCare-Execution-Token", out var execToken) &&
                    executionTokenService is not null)
                {
                    var grant = executionTokenService.ValidateToken(execToken.ToString());
                    if (grant is null)
                    {
                        return (null, null, null, null, null, Unauthorized(ApiErrorResponse.WithError("Invalid or expired worker execution token.")));
                    }

                    var grantUser = await userManager.FindByIdAsync(grant.UserId);
                    if (grantUser is null)
                    {
                        return (null, null, null, null, null, Unauthorized());
                    }

                    var grantRoles = await userManager.GetRolesAsync(grantUser);
                    var grantRole = grantRoles.Contains("Parent", StringComparer.OrdinalIgnoreCase)
                        ? "Parent"
                        : grantRoles.Contains("Child", StringComparer.OrdinalIgnoreCase)
                            ? "Child"
                            : null;
                    if (grantRole is null) return (null, null, null, null, null, Forbid());

                    var resolvedConvId = !string.IsNullOrWhiteSpace(conversationId) &&
                                         !string.Equals(conversationId.Trim(), "default", StringComparison.OrdinalIgnoreCase)
                        ? conversationId.Trim()
                        : grant.ConversationId;

                    return (grant.UserId, grantRole, "execution_token", resolvedConvId, childProfileId ?? grant.ChildProfileId, null);
                }

                return (null, null, null, null, null, BadRequest(ApiErrorResponse.WithError("sessionId is required for service context calls.")));
            }

            var session = await sessionService.GetAuthorizedSessionAsync(sessionId, null, isServiceCall: true, cancellationToken);
            if (session is null || !string.Equals(session.Status, "Active", StringComparison.OrdinalIgnoreCase) || session.EndedAt is not null)
            {
                return (null, null, null, null, null, Unauthorized(ApiErrorResponse.WithError("Voice session is missing or no longer active.")));
            }

            var user = await userManager.FindByIdAsync(session.UserId);
            if (user is null) return (null, null, null, null, null, Unauthorized());

            var roles = await userManager.GetRolesAsync(user);
            var role = roles.Contains("Parent", StringComparer.OrdinalIgnoreCase)
                ? "Parent"
                : roles.Contains("Child", StringComparer.OrdinalIgnoreCase)
                    ? "Child"
                    : null;
            if (role is null) return (null, null, null, null, null, Forbid());

            return (session.UserId, role, "voice_session", conversationId ?? session.ConversationId, childProfileId ?? session.ChildProfileId, null);
        }

        if (User.Identity?.IsAuthenticated != true)
        {
            return (null, null, null, null, null, Unauthorized());
        }

        var (uid, urole, cpId, _) = await ResolveIdentityAsync(childProfileId, cancellationToken);
        if (string.IsNullOrEmpty(uid) || urole is null)
        {
            return (null, null, null, null, null, Forbid());
        }

        return (uid, urole, "asp_net_identity", conversationId, childProfileId ?? cpId, null);
    }
}
