using System.Net;
using System.Net.Http.Json;
using System.Text.RegularExpressions;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Services;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;

namespace DotNet_Project.Tests;

[Collection("WebApp")]
public class VoiceContextIntegrationTests(TestWebApplicationFactory factory)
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
                ["LiveKit:ServiceToken"] = "phase-c-service-token"
            });
        }));

    [Fact]
    public async Task VoiceContinuity_Idempotency_MemoryCandidates_AndHistoryIsolation()
    {
        using var appFactory = ConfiguredFactory();
        var parentClient = appFactory.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = true, HandleCookies = true });
        var childClient = appFactory.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = true, HandleCookies = true });
        var svcClient = appFactory.CreateClient();
        svcClient.DefaultRequestHeaders.Add("X-MindCare-Service-Token", "phase-c-service-token");

        await parentClient.PostAsync("/Account/Register", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["FullName"] = "Phase C Parent", ["Email"] = $"pc_p_{Guid.NewGuid():N}@test.com", ["Password"] = "ParentPass1!", ["ConfirmPassword"] = "ParentPass1!"
        }));
        var addRes = await parentClient.PostAsync("/Parent/AddChild", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["ChildName"] = "Phase C Child", ["DateOfBirth"] = "2015-03-20"
        }));
        var credHtml = await addRes.Content.ReadAsStringAsync();
        var childUsername = Regex.Match(credHtml, @"id=""credChildId""[^>]*>([^<]+)<").Groups[1].Value.Trim();
        var tempPwd = WebUtility.HtmlDecode(Regex.Match(credHtml, @"id=""credTempPassword""[^>]*>([^<]+)<").Groups[1].Value.Trim());

        await childClient.PostAsync("/Account/Login", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["UserNameOrEmail"] = childUsername, ["Password"] = tempPwd
        }));
        await childClient.PostAsync("/Account/ChangePassword", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["CurrentPassword"] = tempPwd, ["NewPassword"] = "ChildPassC1!", ["ConfirmNewPassword"] = "ChildPassC1!"
        }));

        // Day 1: Child starts voice session with shared ConversationId
        var convId = $"conv-maths-{Guid.NewGuid():N}";
        var sess1 = await (await childClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ChildBuddy, PreferredLanguage = VoiceLanguages.English, ConversationId = convId
        })).Content.ReadFromJsonAsync<VoiceSessionResponse>();
        Assert.NotNull(sess1);
        Assert.Equal(convId, sess1!.ConversationId);

        // Idempotent message persistence (same ClientMessageId twice -> same MessageId, no duplicate)
        var msgReq = new VoiceMessageRequest
        {
            SessionId = sess1.SessionId,
            ClientMessageId = "turn-001",
            Sender = "user",
            Message = "I feel nervous about my maths test."
        };
        var msg1 = await (await svcClient.PostAsJsonAsync("/api/voice/messages", msgReq)).Content.ReadFromJsonAsync<VoiceMessageResponse>();
        var msg1Retry = await (await svcClient.PostAsJsonAsync("/api/voice/messages", msgReq)).Content.ReadFromJsonAsync<VoiceMessageResponse>();
        Assert.Equal(msg1!.MessageId, msg1Retry!.MessageId);

        // Eligible memory candidate accepted as Inferred; unsafe clinical candidate rejected
        var okMem = await svcClient.PostAsJsonAsync("/api/voice/memory/candidates", new VoiceMemoryCandidateRequest
        {
            SessionId = sess1.SessionId,
            Category = AIMemoryCategories.Interest,
            Key = "study_break",
            Value = "Likes 5-minute stretching breaks"
        });
        Assert.Equal(HttpStatusCode.OK, okMem.StatusCode);

        var badMem = await svcClient.PostAsJsonAsync("/api/voice/memory/candidates", new VoiceMemoryCandidateRequest
        {
            SessionId = sess1.SessionId,
            Category = AIMemoryCategories.Goal,
            Key = "bad",
            Value = "Diagnose my anxiety disorder"
        });
        Assert.Equal(HttpStatusCode.BadRequest, badMem.StatusCode);

        await svcClient.PostAsJsonAsync("/api/voice/end-session", new VoiceSessionEndRequest
        {
            SessionId = sess1.SessionId, Status = VoiceSessionStatuses.Completed, DurationSeconds = 30
        });

        // Day 2: New voice session resumes continuity & retrieves approved memories
        var sess2 = await (await childClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ChildBuddy, PreferredLanguage = VoiceLanguages.English, ConversationId = convId
        })).Content.ReadFromJsonAsync<VoiceSessionResponse>();

        var ctx2 = await svcClient.GetFromJsonAsync<VoiceContextResponse>($"/api/voice/context?sessionId={sess2!.SessionId}");
        Assert.NotNull(ctx2);
        Assert.Single(ctx2!.RecentConversation);
        Assert.Equal("I feel nervous about my maths test.", ctx2.RecentConversation[0].Message);
        Assert.Contains(ctx2.Memories, m => m.Value.Contains("stretching breaks"));

        using (var scope = appFactory.Services.CreateScope())
        {
            var db = scope.ServiceProvider.GetRequiredService<ApplicationDbContext>();
            var profile = await db.ChildProfiles.SingleAsync(x => x.Id == ctx2.ChildProfileId);
            var planService = scope.ServiceProvider.GetRequiredService<IActionPlanService>();
            var plan = await planService.CreatePlanAsync(profile.ParentUserId, new CreateActionPlanRequest
            {
                ChildProfileId = profile.Id,
                Title = "Voice feedback plan",
                Items =
                [
                    new() { Title = "Completed calm activity", Category = ActionItemCategories.Relaxation },
                    new() { Title = "Skipped movement activity", Category = ActionItemCategories.PhysicalActivity }
                ]
            });
            await planService.RecordChildCompletionAsync(profile.Id, plan.Items[0].Id, new SubmitCompletionRequest
            {
                Status = ActionItemCompletionStatuses.Completed
            });
            await planService.RecordChildCompletionAsync(profile.Id, plan.Items[1].Id, new SubmitCompletionRequest
            {
                Status = ActionItemCompletionStatuses.Skipped
            });
        }

        var childFeedbackContext = await svcClient.GetFromJsonAsync<VoiceContextResponse>(
            $"/api/voice/context?sessionId={sess2.SessionId}");
        Assert.NotNull(childFeedbackContext?.ActivityFeedback);
        Assert.Contains("Completed calm activity", childFeedbackContext!.ActivityFeedback!.RecentCompletedTitles);
        Assert.Contains("Skipped movement activity", childFeedbackContext.ActivityFeedback.RecentSkippedTitles);

        var histRes = await svcClient.GetFromJsonAsync<ChatHistoryResponse>($"/api/voice/conversations/{convId}/history?sessionId={sess2.SessionId}&take=10");
        Assert.NotNull(histRes);
        Assert.Single(histRes!.Messages);

        // ParentBuddy session must NOT see Child's memories or Child's maths test conversation
        var pSess = await (await parentClient.PostAsJsonAsync("/api/voice/session", new VoiceSessionRequest
        {
            VoiceMode = VoiceModes.ParentBuddy, PreferredLanguage = VoiceLanguages.English
        })).Content.ReadFromJsonAsync<VoiceSessionResponse>();

        var pMemories = await svcClient.GetFromJsonAsync<List<AIMemoryItemDto>>($"/api/voice/memory?sessionId={pSess!.SessionId}");
        Assert.NotNull(pMemories);
        Assert.DoesNotContain(pMemories!, m => m.Value.Contains("stretching breaks"));

        var pCtx = await svcClient.GetFromJsonAsync<VoiceContextResponse>($"/api/voice/context?sessionId={pSess.SessionId}");
        Assert.DoesNotContain("nervous about my maths test", pCtx!.FormattedContext);
        Assert.Null(pCtx.ActivityFeedback);
    }
}
