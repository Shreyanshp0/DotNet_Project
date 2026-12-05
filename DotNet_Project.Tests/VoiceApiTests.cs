using System.Net;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using DotNet_Project.Configuration;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services.Voice;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;

namespace DotNet_Project.Tests;

[Collection("WebApp")]
public class VoiceApiTests(TestWebApplicationFactory factory)
{
    private WebApplicationFactory<Program> ConfiguredFactory() =>
        factory.WithWebHostBuilder(b => b.ConfigureAppConfiguration((_, cfg) =>
        {
            cfg.AddInMemoryCollection(new Dictionary<string, string?>
            {
                ["LiveKit:Url"] = "ws://127.0.0.1:7880",
                ["LiveKit:ApiKey"] = "test-lk-key",
                ["LiveKit:ApiSecret"] = "test-lk-secret-which-is-long-enough-for-hs256",
                ["LiveKit:TokenTtlMinutes"] = "10",
                ["LiveKit:ServiceToken"] = "test-python-service-token"
            });
        }));

    [Fact]
    public async Task LiveKitTokenService_GeneratesValidHs256Jwt_AndFailsWhenMissingConfig()
    {
        var missingSvc = new LiveKitTokenService(
            Options.Create(new LiveKitOptions()),
            new ConfigurationBuilder().Build());
        Assert.Throws<LiveKitConfigurationException>(() =>
            missingSvc.GenerateParticipantToken("s1", "room1", "child-1", VoiceModes.ChildBuddy, "u1", 1));

        var opts = new LiveKitOptions
        {
            Url = "ws://127.0.0.1:7880",
            ApiKey = "lk-key",
            ApiSecret = "lk-secret-key-1234567890",
            TokenTtlMinutes = 10
        };
        var svc = new LiveKitTokenService(Options.Create(opts), new ConfigurationBuilder().Build());
        var (token, exp, url) = svc.GenerateParticipantToken("sess1", "mc-voice-1", "child-1", VoiceModes.ChildBuddy, "u1", 7);

        Assert.Equal("ws://127.0.0.1:7880", url);
        Assert.True(exp > DateTime.UtcNow);

        var parts = token.Split('.');
        Assert.Equal(3, parts.Length);

        // Verify HMAC-SHA256 signature
        using var hmac = new HMACSHA256(Encoding.UTF8.GetBytes(opts.ApiSecret));
        var expectedSig = Convert.ToBase64String(hmac.ComputeHash(Encoding.UTF8.GetBytes($"{parts[0]}.{parts[1]}")))
            .TrimEnd('=').Replace('+', '-').Replace('/', '_');
        Assert.Equal(expectedSig, parts[2]);

        var payloadJson = Encoding.UTF8.GetString(Base64UrlDecode(parts[1]));
        using var doc = JsonDocument.Parse(payloadJson);
        Assert.Equal("lk-key", doc.RootElement.GetProperty("iss").GetString());
        Assert.Equal("mc-voice-1", doc.RootElement.GetProperty("video").GetProperty("room").GetString());
        Assert.False(doc.RootElement.GetProperty("video").GetProperty("roomAdmin").GetBoolean());
        Assert.False(doc.RootElement.GetProperty("video").GetProperty("roomCreate").GetBoolean());
    }

    [Fact]
    public async Task VoiceApi_EnforcesAuthRoleIsolationSessionLifecycleContextAndPrivacy()
    {
        using var appFactory = ConfiguredFactory();
        var anonClient = appFactory.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false, HandleCookies = true });

        // 1. Unauthenticated requests rejected
        var unauthSession = await anonClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest());
        Assert.Equal(HttpStatusCode.Unauthorized, unauthSession.StatusCode);
        var unauthCtx = await anonClient.GetAsync("/api/voice/context?sessionId=abc");
        Assert.Equal(HttpStatusCode.Unauthorized, unauthCtx.StatusCode);

        // Register Parent A & Parent B, and Child A under Parent A
        var parentAClient = appFactory.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = true, HandleCookies = true });
        var parentBClient = appFactory.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = true, HandleCookies = true });
        var childAClient = appFactory.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = true, HandleCookies = true });
        var pwd = "ParentPass1!";

        await parentAClient.PostAsync("/Account/Register", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["FullName"] = "Voice Parent A", ["Email"] = $"vpa_{Guid.NewGuid():N}@test.com", ["Password"] = pwd, ["ConfirmPassword"] = pwd
        }));
        await parentBClient.PostAsync("/Account/Register", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["FullName"] = "Voice Parent B", ["Email"] = $"vpb_{Guid.NewGuid():N}@test.com", ["Password"] = pwd, ["ConfirmPassword"] = pwd
        }));

        var addRes = await parentAClient.PostAsync("/Parent/AddChild", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["ChildName"] = "Voice Child A", ["DateOfBirth"] = "2015-06-15"
        }));
        var credHtml = await addRes.Content.ReadAsStringAsync();
        var childUsername = Regex.Match(credHtml, @"id=""credChildId""[^>]*>([^<]+)<").Groups[1].Value.Trim();
        var tempPwd = WebUtility.HtmlDecode(Regex.Match(credHtml, @"id=""credTempPassword""[^>]*>([^<]+)<").Groups[1].Value.Trim());
        var childPwd = "ChildVoice1!";

        await childAClient.PostAsync("/Account/Login", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["UserNameOrEmail"] = childUsername, ["Password"] = tempPwd
        }));
        await childAClient.PostAsync("/Account/ChangePassword", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["CurrentPassword"] = tempPwd, ["NewPassword"] = childPwd, ["ConfirmNewPassword"] = childPwd
        }));

        // Child submits a private journal entry -> must NEVER leak to ParentBuddy voice context
        await childAClient.PostAsJsonAsync("/api/journal/submit", new JournalSubmitRequest
        {
            BestPart = "SECRET_VOICE_JOURNAL_BEST",
            DifficultPart = "SECRET_VOICE_JOURNAL_DIFF",
            DayDescription = "SECRET_VOICE_JOURNAL_DESC",
            Emotion = "Calm"
        });

        // 2. Role & validation checks
        var childParentMode = await childAClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ParentBuddy, PreferredLanguage = VoiceLanguages.English
        });
        Assert.Equal(HttpStatusCode.Forbidden, childParentMode.StatusCode);

        var parentChildMode = await parentAClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ChildBuddy, PreferredLanguage = VoiceLanguages.English
        });
        Assert.Equal(HttpStatusCode.Forbidden, parentChildMode.StatusCode);

        var invalidLang = await childAClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ChildBuddy, PreferredLanguage = "Martian"
        });
        Assert.Equal(HttpStatusCode.BadRequest, invalidLang.StatusCode);

        // 3. Child creates valid ChildBuddy voice session
        var childSessRes = await childAClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ChildBuddy, PreferredLanguage = VoiceLanguages.Hinglish
        });
        Assert.Equal(HttpStatusCode.OK, childSessRes.StatusCode);
        var childSess = await childSessRes.Content.ReadFromJsonAsync<VoiceSessionResponse>();
        Assert.NotNull(childSess);
        Assert.NotEmpty(childSess!.Token);
        Assert.Equal(VoiceLanguages.Hinglish, childSess.PreferredLanguage);

        // 4. Cross-user session isolation (Parent A & Parent B cannot use Child A's sessionId)
        Assert.Equal(HttpStatusCode.NotFound, (await parentBClient.GetAsync($"/api/voice/context?sessionId={childSess.SessionId}")).StatusCode);

        // 5. Python service auth: invalid token -> 401; valid token -> fetches context, persists turns & events, ends session
        var badSvcClient = appFactory.CreateClient();
        badSvcClient.DefaultRequestHeaders.Add("X-MindCare-Service-Token", "wrong-token");
        Assert.Equal(HttpStatusCode.Unauthorized, (await badSvcClient.GetAsync($"/api/voice/context?sessionId={childSess.SessionId}")).StatusCode);

        var pySvcClient = appFactory.CreateClient();
        pySvcClient.DefaultRequestHeaders.Add("X-MindCare-Service-Token", "test-python-service-token");

        var childVoiceCtx = await pySvcClient.GetFromJsonAsync<VoiceContextResponse>($"/api/voice/context?sessionId={childSess.SessionId}");
        Assert.NotNull(childVoiceCtx);
        Assert.Equal(VoiceModes.ChildBuddy, childVoiceCtx!.VoiceMode);
        Assert.Equal("Voice", childVoiceCtx.ChildFirstName);

        var emotionRequest = new VoiceEmotionObservationRequest
        {
            SessionId = childSess.SessionId,
            SourceTurnId = "emotion-turn-1",
            Origin = EmotionalObservationTypes.Inferred,
            State = "nervousness",
            EvidenceStrength = "moderate",
            EvidenceQuality = "good",
            AnalysisQuality = "usable",
            Uncertainty = "low"
        };
        Assert.Equal(HttpStatusCode.Forbidden,
            (await childAClient.PostAsJsonAsync("/api/voice/emotional-observations", emotionRequest)).StatusCode);
        var consentOffResponse = await pySvcClient.PostAsJsonAsync(
            "/api/voice/emotional-observations", emotionRequest);
        Assert.Equal(HttpStatusCode.OK, consentOffResponse.StatusCode);
        Assert.False((await consentOffResponse.Content.ReadFromJsonAsync<JsonElement>()).GetProperty("persisted").GetBoolean());

        using (var scope = appFactory.Services.CreateScope())
        {
            var db = scope.ServiceProvider.GetRequiredService<ApplicationDbContext>();
            var profile = await db.ChildProfiles.SingleAsync(x => x.Id == childVoiceCtx.ChildProfileId);
            profile.EmotionalMemoryChildAssentedAtUtc = DateTime.UtcNow;
            profile.EmotionalMemoryParentConsentedAtUtc = DateTime.UtcNow;
            await db.SaveChangesAsync();
        }

        var consentOnResponse = await pySvcClient.PostAsJsonAsync(
            "/api/voice/emotional-observations", emotionRequest);
        Assert.True((await consentOnResponse.Content.ReadFromJsonAsync<JsonElement>()).GetProperty("persisted").GetBoolean());
        var duplicateResponse = await pySvcClient.PostAsJsonAsync(
            "/api/voice/emotional-observations", emotionRequest);
        Assert.True((await duplicateResponse.Content.ReadFromJsonAsync<JsonElement>()).GetProperty("persisted").GetBoolean());

        var childMemoryCtx = await pySvcClient.GetFromJsonAsync<VoiceContextResponse>(
            $"/api/voice/context?sessionId={childSess.SessionId}");
        Assert.NotNull(childMemoryCtx);
        Assert.Contains("nervousness", childMemoryCtx!.EmotionalMemoryContext);
        Assert.DoesNotContain("transcript", childMemoryCtx.EmotionalMemoryContext, StringComparison.OrdinalIgnoreCase);

        var msgRes = await pySvcClient.PostAsJsonAsync("/api/voice/messages", new VoiceMessageRequest
        {
            SessionId = childSess.SessionId,
            Sender = "user",
            Message = "I feel stressed about my homework",
            Language = "English"
        });
        Assert.Equal(HttpStatusCode.OK, msgRes.StatusCode);

        var evtRes = await pySvcClient.PostAsJsonAsync("/api/voice/events", new VoiceEventRequest
        {
            SessionId = childSess.SessionId,
            EventType = "session_started"
        });
        Assert.Equal(HttpStatusCode.OK, evtRes.StatusCode);

        var endRes = await pySvcClient.PostAsJsonAsync("/api/voice/end-session", new VoiceSessionEndRequest
        {
            SessionId = childSess.SessionId,
            Status = VoiceSessionStatuses.Interrupted,
            DurationSeconds = 42
        });
        Assert.Equal(HttpStatusCode.OK, endRes.StatusCode);

        // Inactive session rejects new messages
        var postAfterEnd = await pySvcClient.PostAsJsonAsync("/api/voice/messages", new VoiceMessageRequest
        {
            SessionId = childSess.SessionId, Sender = "user", Message = "After end"
        });
        Assert.Equal(HttpStatusCode.BadRequest, postAfterEnd.StatusCode);

        // 6. Parent A creates ParentBuddy session -> context excludes raw journal text and child chats
        var parentSessRes = await parentAClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ParentBuddy,
            PreferredLanguage = VoiceLanguages.Hindi,
            ChildProfileId = childVoiceCtx.ChildProfileId
        });
        Assert.Equal(HttpStatusCode.OK, parentSessRes.StatusCode);
        var parentSess = await parentSessRes.Content.ReadFromJsonAsync<VoiceSessionResponse>();

        // Parent B cannot create ParentBuddy session targeting Parent A's child
        var idorSess = await parentBClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ParentBuddy,
            PreferredLanguage = VoiceLanguages.English,
            ChildProfileId = childVoiceCtx.ChildProfileId
        });
        Assert.Equal(HttpStatusCode.Forbidden, idorSess.StatusCode);

        var parentVoiceCtx = await pySvcClient.GetFromJsonAsync<VoiceContextResponse>($"/api/voice/context?sessionId={parentSess!.SessionId}");
        Assert.NotNull(parentVoiceCtx);
        Assert.Equal(VoiceModes.ParentBuddy, parentVoiceCtx!.VoiceMode);
        Assert.Empty(parentVoiceCtx.EmotionalMemoryContext);
        Assert.DoesNotContain("SECRET_VOICE_JOURNAL_BEST", parentVoiceCtx.FormattedContext);
        Assert.DoesNotContain("SECRET_VOICE_JOURNAL_DIFF", parentVoiceCtx.FormattedContext);
        Assert.DoesNotContain("I feel stressed about my homework", parentVoiceCtx.FormattedContext);
    }

    [Fact]
    public async Task MissingLiveKitConfig_ReturnsServiceUnavailable()
    {
        using var noLkFactory = factory.WithWebHostBuilder(b => b.ConfigureAppConfiguration((_, cfg) =>
        {
            cfg.AddInMemoryCollection(new Dictionary<string, string?>
            {
                ["LiveKit:Url"] = "",
                ["LiveKit:ApiKey"] = "",
                ["LiveKit:ApiSecret"] = ""
            });
        }));

        var client = noLkFactory.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = true, HandleCookies = true });
        await client.PostAsync("/Account/Register", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["FullName"] = "No LK Parent", ["Email"] = $"nolk_{Guid.NewGuid():N}@test.com", ["Password"] = "ParentPass1!", ["ConfirmPassword"] = "ParentPass1!"
        }));

        var res = await client.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ParentBuddy, PreferredLanguage = VoiceLanguages.English
        });
        Assert.Equal(HttpStatusCode.ServiceUnavailable, res.StatusCode);
    }

    private static byte[] Base64UrlDecode(string input)
    {
        var padded = input.Replace('-', '+').Replace('_', '/');
        switch (padded.Length % 4)
        {
            case 2: padded += "=="; break;
            case 3: padded += "="; break;
        }
        return Convert.FromBase64String(padded);
    }
}
