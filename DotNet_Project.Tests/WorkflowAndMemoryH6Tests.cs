using System.Net;
using System.Net.Http.Json;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services;
using DotNet_Project.Services.Capabilities;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;

namespace DotNet_Project.Tests;

[Collection("WebApp")]
public class WorkflowAndMemoryH6Tests(TestWebApplicationFactory factory)
{
    [Fact]
    public async Task WorkflowPersistenceService_EnforcesLimitsOwnershipAndRecovery()
    {
        var (db, conn, _, childA, profileA) = await TestDbContextFactory.CreateSeededTestContextAsync();
        using var _ = conn;
        using var __ = db;

        var metrics = new CapabilityObservabilityMetrics();
        var svc = new WorkflowPersistenceService(db, metrics);
        var sessionId = $"wf-sess-{Guid.NewGuid():N}";

        var (wf1, err1) = await svc.UpsertAsync(new WorkflowUpsertRequest
        {
            WorkflowId = "wf-1",
            SessionId = sessionId,
            WorkflowType = "calm_relax_routine",
            State = WorkflowStates.Paused,
            CurrentStepIndex = 1,
            StepsJson = """[{"capability":"breathing.start","status":"completed"}]""",
            CorrelationId = "corr-1",
            ChildProfileId = profileA.Id
        }, childA.Id, "Child", VoiceModes.ChildBuddy);
        Assert.Null(err1);
        Assert.NotNull(wf1);

        // Owner isolation
        Assert.Null(await svc.GetAsync("wf-1", "other-user"));
        Assert.NotNull(await svc.GetAsync("wf-1", childA.Id));

        // Recoverable session query returns paused workflow
        var recoverable = await svc.GetRecoverableForSessionAsync(sessionId, childA.Id);
        Assert.Single(recoverable);
        Assert.Equal("wf-1", recoverable[0].WorkflowId);

        // Max pending per session (2) enforced
        var (wf2, _) = await svc.UpsertAsync(new WorkflowUpsertRequest
        {
            WorkflowId = "wf-2",
            SessionId = sessionId,
            WorkflowType = "journal_guided_routine",
            State = WorkflowStates.WaitingForConfirmation,
            CorrelationId = "corr-2"
        }, childA.Id, "Child", VoiceModes.ChildBuddy);
        Assert.NotNull(wf2);

        var (wf3, err3) = await svc.UpsertAsync(new WorkflowUpsertRequest
        {
            WorkflowId = "wf-3",
            SessionId = sessionId,
            WorkflowType = "daily_wellbeing_routine",
            State = WorkflowStates.WaitingForInput,
            CorrelationId = "corr-3"
        }, childA.Id, "Child", VoiceModes.ChildBuddy);
        Assert.Null(wf3);
        Assert.Contains("Maximum pending workflows", err3);

        // Transition to COMPLETED updates observability metrics
        var (completed, _) = await svc.UpsertAsync(new WorkflowUpsertRequest
        {
            WorkflowId = "wf-1",
            SessionId = sessionId,
            WorkflowType = "calm_relax_routine",
            State = WorkflowStates.Completed,
            CurrentStepIndex = 2,
            CorrelationId = "corr-1"
        }, childA.Id, "Child", VoiceModes.ChildBuddy);
        Assert.Equal(WorkflowStates.Completed, completed!.State);
        Assert.Equal(2, metrics.Snapshot().WorkflowsCreated);
        Assert.Equal(1, metrics.Snapshot().WorkflowsCompleted);
    }

    [Fact]
    public async Task AIMemoryService_RespectsDoNotRemember_AndExtractsActivityAndLanguagePreferences()
    {
        var (db, conn, parent, _, profile) = await TestDbContextFactory.CreateSeededTestContextAsync();
        using var _ = conn;
        using var __ = db;

        var memSvc = new AIMemoryService(db);

        // Explicit do-not-remember directive blocks storage
        await memSvc.ExtractAndStoreFromChildTurnAsync(
            profile.Id,
            "conv-dnr",
            "Don't remember this: I like painting and breathing helps me.",
            []);
        Assert.Empty(await memSvc.GetChildMemoriesAsync(profile.Id));

        // Safe activity & language preferences extracted and isolated from parent
        await memSvc.ExtractAndStoreFromChildTurnAsync(
            profile.Id,
            "conv-pref",
            "Breathing helps me calm down and please talk in Hindi.",
            []);
        var childMems = await memSvc.GetChildMemoriesAsync(profile.Id);
        Assert.Contains(childMems, m => m.Category == AIMemoryCategories.ActivityPreference);
        Assert.Contains(childMems, m => m.Key == "language_preference" && m.Value == "Hindi");

        await memSvc.ExtractAndStoreFromChildTurnAsync(
            profile.Id,
            "conv-support",
            "Please listen before offering advice, and please do not suggest breathing exercises.",
            []);
        var supportMems = await memSvc.GetChildMemoriesAsync(profile.Id);
        Assert.Contains(supportMems, m =>
            m.Category == AIMemoryCategories.CommunicationPreference &&
            m.Key == "support_style" &&
            m.SourceType == "UserStated");
        Assert.Contains(supportMems, m =>
            m.Category == AIMemoryCategories.ActivityPreference && m.Key == "declined_activity_breathing");
        Assert.Empty(await memSvc.GetParentMemoriesAsync(parent.Id));
    }

    [Fact]
    public async Task MetricsEndpoint_RequiresAuth()
    {
        var anon = factory.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false });
        var resp = await anon.GetAsync("/api/capabilities/metrics");
        Assert.Equal(HttpStatusCode.Unauthorized, resp.StatusCode);
    }
}
