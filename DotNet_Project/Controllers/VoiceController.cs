using System.Security.Cryptography;
using System.Text;
using DotNet_Project.Configuration;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services;
using DotNet_Project.Services.Voice;
using Microsoft.AspNetCore.Antiforgery;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Extensions.Options;

namespace DotNet_Project.Controllers;

[ApiController]
[Route("api/voice")]
public class VoiceController(
    UserManager<ApplicationUser> userManager,
    IVoiceSessionService sessionService,
    IVoiceContextService contextService,
    IEmotionalMemoryService emotionalMemoryService,
    IVoiceConversationService conversationService,
    IAIMemoryService aiMemoryService,
    IOptions<LiveKitOptions> liveKitOptions,
    IConfiguration configuration,
    IAntiforgery antiforgery,
    ILogger<VoiceController> logger) : ControllerBase
{
    [HttpPost("session")]
    [Authorize(Roles = "Parent,Child")]
    [ValidateAntiForgeryToken]
    public async Task<IActionResult> CreateSession([FromBody] VoiceSessionRequest request, CancellationToken cancellationToken)
    {
        var userId = userManager.GetUserId(User);
        if (string.IsNullOrEmpty(userId)) return Unauthorized();

        var isParent = User.IsInRole("Parent");
        var isChild = User.IsInRole("Child");

        try
        {
            var result = await sessionService.CreateSessionAsync(userId, isParent, isChild, request, cancellationToken);
            return Ok(result);
        }
        catch (UnauthorizedAccessException ex)
        {
            return StatusCode(StatusCodes.Status403Forbidden, ApiErrorResponse.WithError(ex.Message));
        }
        catch (ArgumentException ex)
        {
            return BadRequest(ApiErrorResponse.WithError(ex.Message));
        }
        catch (VoiceSessionConflictException ex)
        {
            return Conflict(ApiErrorResponse.WithError(ex.Message));
        }
        catch (LiveKitConfigurationException ex)
        {
            logger.LogWarning("Voice session creation blocked: missing LiveKit keys ({MissingKeys}).", string.Join(", ", ex.MissingKeys));
            return StatusCode(StatusCodes.Status503ServiceUnavailable, ApiErrorResponse.WithError(ex.Message));
        }
        catch (InvalidOperationException ex)
        {
            logger.LogError(ex, "LiveKit token generation failed.");
            return StatusCode(StatusCodes.Status500InternalServerError, ApiErrorResponse.WithError("Failed to generate voice session token."));
        }
    }

    [HttpGet("context")]
    public async Task<IActionResult> GetContext([FromQuery] string sessionId, CancellationToken cancellationToken)
    {
        var auth = await AuthorizeUserOrServiceAsync(validateAntiforgery: false);
        if (auth.FailureResult is not null) return auth.FailureResult;

        var session = await sessionService.GetAuthorizedSessionAsync(sessionId, auth.UserId, auth.IsServiceCall, cancellationToken);
        if (session is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice session not found or access denied."));
        }

        var context = await contextService.BuildVoiceContextAsync(session, cancellationToken);
        if (context is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice context is unavailable for this session."));
        }

        return Ok(context);
    }

    [HttpGet("conversations/{conversationId}/history")]
    public async Task<IActionResult> GetConversationHistory(
        [FromRoute] string conversationId,
        [FromQuery] string sessionId,
        [FromQuery] int take = 12,
        CancellationToken cancellationToken = default)
    {
        var auth = await AuthorizeUserOrServiceAsync(validateAntiforgery: false);
        if (auth.FailureResult is not null) return auth.FailureResult;

        var session = await sessionService.GetAuthorizedSessionAsync(sessionId, auth.UserId, auth.IsServiceCall, cancellationToken);
        if (session is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice session not found or access denied."));
        }

        var messages = await contextService.GetConversationHistoryAsync(session, conversationId, take, cancellationToken);
        return Ok(new ChatHistoryResponse { ConversationId = conversationId, Messages = messages });
    }

    [HttpGet("memory")]
    public async Task<IActionResult> GetMemory([FromQuery] string sessionId, CancellationToken cancellationToken)
    {
        var auth = await AuthorizeUserOrServiceAsync(validateAntiforgery: false);
        if (auth.FailureResult is not null) return auth.FailureResult;

        var session = await sessionService.GetAuthorizedSessionAsync(sessionId, auth.UserId, auth.IsServiceCall, cancellationToken);
        if (session is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice session not found or access denied."));
        }

        var items = await contextService.GetMemoriesAsync(session, cancellationToken);
        return Ok(items);
    }

    [HttpPost("memory/candidates")]
    public async Task<IActionResult> PostMemoryCandidate([FromBody] VoiceMemoryCandidateRequest request, CancellationToken cancellationToken)
    {
        var auth = await AuthorizeUserOrServiceAsync(validateAntiforgery: true);
        if (auth.FailureResult is not null) return auth.FailureResult;

        var session = await sessionService.GetAuthorizedSessionAsync(request.SessionId, auth.UserId, auth.IsServiceCall, cancellationToken);
        if (session is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice session not found or access denied."));
        }

        var convId = string.IsNullOrWhiteSpace(session.ConversationId) ? $"voice-{session.SessionId}" : session.ConversationId;
        var upsert = new UpsertMemoryRequest
        {
            Category = request.Category,
            Key = request.Key,
            Value = request.Value,
            Confidence = AIMemoryConfidence.Inferred,
            ExpiresAt = DateTime.UtcNow.AddDays(60)
        };

        AIMemoryItem? saved = session.VoiceMode == VoiceModes.ChildBuddy && session.ChildProfileId.HasValue
            ? await aiMemoryService.UpsertChildMemoryAsync(session.ChildProfileId.Value, upsert, "VoiceCandidate", convId, cancellationToken)
            : (session.VoiceMode == VoiceModes.ParentBuddy
                ? await aiMemoryService.UpsertParentMemoryAsync(session.UserId, upsert, "VoiceCandidate", convId, cancellationToken)
                : null);

        if (saved is null)
        {
            return BadRequest(ApiErrorResponse.WithError("Memory candidate rejected by privacy/safety policy."));
        }

        return Ok(new AIMemoryItemDto
        {
            Id = saved.Id,
            Category = saved.Category,
            Key = saved.Key,
            Value = saved.Value,
            SourceType = saved.SourceType,
            Confidence = saved.Confidence,
            ExpiresAt = saved.ExpiresAt,
            UpdatedAt = saved.UpdatedAt
        });
    }

    [HttpPost("emotional-observations")]
    public async Task<IActionResult> PostEmotionalObservation(
        [FromBody] VoiceEmotionObservationRequest request,
        CancellationToken cancellationToken)
    {
        var auth = await AuthorizeUserOrServiceAsync(validateAntiforgery: false);
        if (auth.FailureResult is not null) return auth.FailureResult;
        if (!auth.IsServiceCall) return Forbid();

        var session = await sessionService.GetAuthorizedSessionAsync(
            request.SessionId, auth.UserId, auth.IsServiceCall, cancellationToken);
        if (session is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice session not found or access denied."));
        }

        try
        {
            var saved = await emotionalMemoryService.SaveVoiceObservationAsync(session, request, cancellationToken);
            return Ok(new { persisted = saved });
        }
        catch (ArgumentException ex)
        {
            return BadRequest(ApiErrorResponse.WithError(ex.Message));
        }
    }

    [HttpPost("emotional-observations/correction")]
    public async Task<IActionResult> CorrectEmotionalObservation(
        [FromBody] VoiceEmotionCorrectionRequest request,
        CancellationToken cancellationToken)
    {
        var auth = await AuthorizeUserOrServiceAsync(validateAntiforgery: false);
        if (auth.FailureResult is not null) return auth.FailureResult;
        if (!auth.IsServiceCall) return Forbid();

        var session = await sessionService.GetAuthorizedSessionAsync(
            request.SessionId, auth.UserId, auth.IsServiceCall, cancellationToken);
        if (session is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice session not found or access denied."));
        }

        var corrected = await emotionalMemoryService.CorrectVoiceObservationAsync(
            session, request.SourceTurnId, cancellationToken);
        return Ok(new { corrected });
    }

    [HttpPost("messages")]
    public async Task<IActionResult> PostMessage([FromBody] VoiceMessageRequest request, CancellationToken cancellationToken)
    {
        var auth = await AuthorizeUserOrServiceAsync(validateAntiforgery: true);
        if (auth.FailureResult is not null) return auth.FailureResult;

        var session = await sessionService.GetAuthorizedSessionAsync(request.SessionId, auth.UserId, auth.IsServiceCall, cancellationToken);
        if (session is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice session not found or access denied."));
        }

        try
        {
            var result = await conversationService.PersistMessageAsync(session, request, cancellationToken);
            return Ok(result);
        }
        catch (ArgumentException ex)
        {
            return BadRequest(ApiErrorResponse.WithError(ex.Message));
        }
        catch (InvalidOperationException ex)
        {
            return BadRequest(ApiErrorResponse.WithError(ex.Message));
        }
    }

    [HttpPost("events")]
    public async Task<IActionResult> PostEvent([FromBody] VoiceEventRequest request, CancellationToken cancellationToken)
    {
        var auth = await AuthorizeUserOrServiceAsync(validateAntiforgery: true);
        if (auth.FailureResult is not null) return auth.FailureResult;

        var session = await sessionService.GetAuthorizedSessionAsync(request.SessionId, auth.UserId, auth.IsServiceCall, cancellationToken);
        if (session is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice session not found or access denied."));
        }

        try
        {
            await sessionService.RecordEventAsync(session, request, cancellationToken);
            return Ok(new { recorded = true, request.SessionId, request.EventType });
        }
        catch (ArgumentException ex)
        {
            return BadRequest(ApiErrorResponse.WithError(ex.Message));
        }
    }

    [HttpPost("end-session")]
    public async Task<IActionResult> EndSession([FromBody] VoiceSessionEndRequest request, CancellationToken cancellationToken)
    {
        var auth = await AuthorizeUserOrServiceAsync(validateAntiforgery: true);
        if (auth.FailureResult is not null) return auth.FailureResult;

        var session = await sessionService.GetAuthorizedSessionAsync(request.SessionId, auth.UserId, auth.IsServiceCall, cancellationToken);
        if (session is null)
        {
            return NotFound(ApiErrorResponse.WithError("Voice session not found or access denied."));
        }

        try
        {
            var ended = await sessionService.EndSessionAsync(session, request, cancellationToken);
            return Ok(new
            {
                ended.SessionId,
                ended.Status,
                ended.StartedAt,
                ended.EndedAt,
                ended.DurationSeconds,
                ended.TurnCount
            });
        }
        catch (ArgumentException ex)
        {
            return BadRequest(ApiErrorResponse.WithError(ex.Message));
        }
    }

    private async Task<(bool IsServiceCall, string? UserId, IActionResult? FailureResult)> AuthorizeUserOrServiceAsync(bool validateAntiforgery)
    {
        if (Request.Headers.TryGetValue("X-MindCare-Service-Token", out var providedToken))
        {
            var expected = !string.IsNullOrWhiteSpace(liveKitOptions.Value.ServiceToken)
                ? liveKitOptions.Value.ServiceToken
                : configuration["MINDCARE_SERVICE_TOKEN"];

            if (string.IsNullOrWhiteSpace(expected) ||
                !FixedTimeEquals(providedToken.ToString(), expected))
            {
                return (false, null, Unauthorized(ApiErrorResponse.WithError("Invalid service authentication token.")));
            }
            return (true, null, null);
        }

        if (User.Identity?.IsAuthenticated != true)
        {
            return (false, null, Unauthorized(ApiErrorResponse.WithError("Authentication required.")));
        }

        if (validateAntiforgery)
        {
            try
            {
                await antiforgery.ValidateRequestAsync(HttpContext);
            }
            catch (AntiforgeryValidationException)
            {
                return (false, null, BadRequest(ApiErrorResponse.WithError("Invalid antiforgery token.")));
            }
        }

        return (false, userManager.GetUserId(User), null);
    }

    private static bool FixedTimeEquals(string a, string b)
    {
        var aBytes = Encoding.UTF8.GetBytes(a);
        var bBytes = Encoding.UTF8.GetBytes(b);
        return aBytes.Length == bBytes.Length && CryptographicOperations.FixedTimeEquals(aBytes, bBytes);
    }
}
