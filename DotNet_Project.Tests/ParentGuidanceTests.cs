using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services;
using DotNet_Project.Services.Capabilities;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.Logging.Abstractions;

namespace DotNet_Project.Tests;

public class ParentGuidanceTests
{
    private static ParentGuidanceService CreateService(DotNet_Project.Data.ApplicationDbContext db)
    {
        // No API key, so the deterministic rule-based path is exercised.
        var gemini = new GeminiAiService(new HttpClient(), new ConfigurationBuilder().Build(), NullLogger<GeminiAiService>.Instance);
        return new ParentGuidanceService(db, new WellbeingReportDataService(db), gemini, NullLogger<ParentGuidanceService>.Instance);
    }

    private static ChatMessage Message(int childId, string text, string sender = "child") =>
        new() { ChildProfileId = childId, ConversationId = "conv-1", Sender = sender, Message = text, CreatedAt = DateTime.UtcNow };

    [Fact]
    public void Analyzer_CountsThemesAndSafety_ByWholeWord()
    {
        var result = ConversationSignalAnalyzer.Analyze(
            [("a", "I am worried about my exam"), ("a", "I want to die"), ("b", "the latest classic movie")], 1);

        Assert.Equal(3, result.ChildMessageCount);
        Assert.Equal(2, result.ConversationCount);
        Assert.Equal(1, result.ThemeCounts["School and studies"]);
        Assert.Equal(1, result.ThemeCounts["Worry and stress"]);
        Assert.Equal(1, result.ImmediateDangerMessageCount);
    }

    [Fact]
    public async Task Guidance_UsesConversations_WithoutExposingText_AndIsStoredOnce()
    {
        var (db, conn, parent, _, profile) = await TestDbContextFactory.CreateSeededTestContextAsync();
        await using var _1 = conn;
        db.ChatMessages.Add(Message(profile.Id, "My exam secret-phrase-123 makes me worried"));
        db.ChatMessages.Add(Message(profile.Id, "buddy reply about school", "buddy"));
        await db.SaveChangesAsync();
        var service = CreateService(db);

        var first = await service.GetOrGenerateAsync(parent.Id, profile.Id);
        var second = await service.GetOrGenerateAsync(parent.Id, profile.Id);

        Assert.NotNull(first);
        Assert.NotNull(second);
        Assert.Equal(1, first.Evidence.Conversations.ChildMessageCount);
        Assert.NotEmpty(first.Content.WhatToDo);
        Assert.NotEmpty(first.Content.WhatNotToDo);
        var row = Assert.Single(db.ParentGuidanceReports);
        Assert.DoesNotContain("secret-phrase-123", row.EvidenceJson + row.ContentJson + service.FormatForAssistant(first));
    }

    [Fact]
    public async Task Guidance_NewDangerMessage_AddsHistoryRow_AndPutsCheckInFirst()
    {
        var (db, conn, parent, _, profile) = await TestDbContextFactory.CreateSeededTestContextAsync();
        await using var _1 = conn;
        db.ChatMessages.Add(Message(profile.Id, "school was fine"));
        await db.SaveChangesAsync();
        var service = CreateService(db);
        await service.GetOrGenerateAsync(parent.Id, profile.Id);

        db.ChatMessages.Add(Message(profile.Id, "I want to hurt myself"));
        await db.SaveChangesAsync();
        var updated = await service.GetOrGenerateAsync(parent.Id, profile.Id);

        Assert.True(updated!.NeedsCheckInNow);
        Assert.StartsWith("Check on your child today", updated.Content.WhatToDo[0]);
        Assert.Contains("URGENT", service.FormatForAssistant(updated));
        Assert.Equal(2, db.ParentGuidanceReports.Count());
    }

    [Fact]
    public async Task Guidance_IsNullForOtherParent_AndForChildWithNoData()
    {
        var (db, conn, parent, _, profile) = await TestDbContextFactory.CreateSeededTestContextAsync();
        await using var _1 = conn;
        var service = CreateService(db);

        Assert.Null(await service.GetOrGenerateAsync(parent.Id, profile.Id));
        db.ChatMessages.Add(Message(profile.Id, "hello"));
        await db.SaveChangesAsync();
        Assert.Null(await service.GetOrGenerateAsync("someone-else", profile.Id));
    }

    [Theory]
    [InlineData("What should I do about this report?", true)]
    [InlineData("What not to do with my child?", true)]
    [InlineData("How can I support my daughter?", true)]
    [InlineData("Open the weekly insights page", false)]
    [InlineData("What should I discuss with him?", false)]
    public void ParentAdviceRequests_AreDetected(string message, bool expected) =>
        Assert.Equal(expected, WorkerRequestRouter.IsParentAdviceRequest(message));
}
