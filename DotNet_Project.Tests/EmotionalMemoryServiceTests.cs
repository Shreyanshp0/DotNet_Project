using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Tests;

public class EmotionalMemoryServiceTests
{
    [Fact]
    public async Task VoiceMemoryRequiresBothConsentsAndIsIdempotentCorrectableAndExpiring()
    {
        var (db, connection, _, child, profile) = await TestDbContextFactory.CreateSeededTestContextAsync();
        await using var _ = connection;
        var session = await AddChildSessionAsync(db, child, profile);
        var service = new EmotionalMemoryService(db);
        var request = ValidObservation(session.SessionId, "turn-1");

        Assert.False(await service.SaveVoiceObservationAsync(session, request));
        Assert.Empty(await db.EmotionalObservations.ToListAsync());

        Assert.True(await service.SetConsentAsync(profile.Id, childConsent: true, enabled: true));
        Assert.False(await service.SaveVoiceObservationAsync(session, request));
        Assert.True(await service.SetConsentAsync(profile.Id, childConsent: false, enabled: true));
        Assert.True(await service.SaveVoiceObservationAsync(session, request));
        Assert.True(await service.SaveVoiceObservationAsync(session, request));

        var observation = await db.EmotionalObservations.SingleAsync();
        Assert.Equal(TimeSpan.FromDays(30), observation.ExpiresAtUtc - observation.CreatedAtUtc);
        Assert.True(await service.CorrectVoiceObservationAsync(session, "turn-1"));
        Assert.Equal(EmotionalObservationTypes.Corrected,
            (await db.EmotionalObservations.SingleAsync()).CorrectionStatus);
        Assert.False(await service.CorrectVoiceObservationAsync(session, "turn-1"));

        Assert.True(await service.DeleteVoiceObservationAsync(profile.Id, observation.Id));
        Assert.Empty(await db.EmotionalObservations.ToListAsync());
        Assert.True(await service.SaveVoiceObservationAsync(session, ValidObservation(session.SessionId, "turn-expiry")));
        Assert.Equal(1, await service.DeleteExpiredObservationsAsync(DateTime.UtcNow.AddDays(31)));
        Assert.Empty(await db.EmotionalObservations.ToListAsync());
    }

    [Fact]
    public async Task TimelineUsesSafeSourceProjectionsAndPagesChronologically()
    {
        var (db, connection, _, child, profile) = await TestDbContextFactory.CreateSeededTestContextAsync();
        await using var _ = connection;
        var service = new EmotionalMemoryService(db);
        await service.SetConsentAsync(profile.Id, childConsent: true, enabled: true);
        await service.SetConsentAsync(profile.Id, childConsent: false, enabled: true);

        var now = DateTime.UtcNow;
        var today = ReportingTimeZone.GetToday(now);
        db.MoodEntries.Add(new MoodEntry
        {
            ChildProfileId = profile.Id,
            Mood = "Worried",
            Reason = "PRIVATE_MOOD_REASON",
            CreatedAt = now
        });
        db.JournalEntries.Add(new JournalEntry
        {
            ChildProfileId = profile.Id,
            EntryDate = today,
            BestPart = "PRIVATE_JOURNAL_TEXT",
            DifficultPart = "PRIVATE_JOURNAL_DIFFICULTY",
            DayDescription = "PRIVATE_JOURNAL_DESCRIPTION",
            Emotion = "Calm",
            CreatedAt = now
        });
        var assessment = new Assessment
        {
            ChildProfileId = profile.Id,
            AssessmentDate = today,
            Status = "Submitted",
            CreatedAt = now,
            AIReport = new AIReport { OverallPattern = "Positive" }
        };
        db.Assessments.Add(assessment);
        await db.SaveChangesAsync();

        var session = await AddChildSessionAsync(db, child, profile);
        Assert.True(await service.SaveVoiceObservationAsync(session, ValidObservation(session.SessionId, "turn-2")));
        var pageOne = await service.GetSnapshotAsync(profile.Id, page: 1, pageSize: 2);
        var pageTwo = await service.GetSnapshotAsync(profile.Id, page: 2, pageSize: 2);

        Assert.True(pageOne.IsEnabled);
        Assert.Equal(4, pageOne.TotalCount);
        Assert.Equal(2, pageOne.Items.Count);
        Assert.True(pageOne.HasMore);
        Assert.Equal(2, pageTwo.Items.Count);
        Assert.False(pageTwo.HasMore);
        var allItems = pageOne.Items.Concat(pageTwo.Items).ToList();
        Assert.Contains(allItems, x => x.SourceType == "Mood check-in" && x.Value == "Worried");
        Assert.Contains(allItems, x => x.SourceType == "Journal emotion" && x.Value == "Calm");
        Assert.Contains(allItems, x => x.SourceType == "Well-being assessment" && x.Value == "Positive");
        Assert.Contains(allItems, x => x.SourceType == "Voice Buddy" && x.EvidenceType == "Explicit self-report");
        Assert.DoesNotContain("PRIVATE_", pageOne.FormattedContext);
        Assert.DoesNotContain("PRIVATE_", pageTwo.FormattedContext);
        Assert.Contains("not a feeling label", pageOne.FormattedContext);
    }

    [Fact]
    public async Task RevokingEitherConsentDeletesVoiceMemoryAndDisablesTimeline()
    {
        var (db, connection, _, child, profile) = await TestDbContextFactory.CreateSeededTestContextAsync();
        await using var _ = connection;
        var service = new EmotionalMemoryService(db);
        await service.SetConsentAsync(profile.Id, childConsent: true, enabled: true);
        await service.SetConsentAsync(profile.Id, childConsent: false, enabled: true);
        var session = await AddChildSessionAsync(db, child, profile);
        Assert.True(await service.SaveVoiceObservationAsync(session, ValidObservation(session.SessionId, "turn-3")));

        Assert.True(await service.SetConsentAsync(profile.Id, childConsent: false, enabled: false));
        Assert.Empty(await db.EmotionalObservations.ToListAsync());
        Assert.False((await service.GetSnapshotAsync(profile.Id)).IsEnabled);
    }

    [Fact]
    public async Task InferredVoiceMemoryRejectsWeakOrUncertainObservations()
    {
        var (db, connection, _, child, profile) = await TestDbContextFactory.CreateSeededTestContextAsync();
        await using var _ = connection;
        var service = new EmotionalMemoryService(db);
        await service.SetConsentAsync(profile.Id, childConsent: true, enabled: true);
        await service.SetConsentAsync(profile.Id, childConsent: false, enabled: true);
        var session = await AddChildSessionAsync(db, child, profile);
        var weak = ValidObservation(session.SessionId, "turn-4");
        weak.Origin = EmotionalObservationTypes.Inferred;
        weak.EvidenceStrength = "weak";

        await Assert.ThrowsAsync<ArgumentException>(() => service.SaveVoiceObservationAsync(session, weak));
        Assert.Empty(await db.EmotionalObservations.ToListAsync());
    }

    [Fact]
    public async Task WeeklyPatternRequiresThreeDistinctReportingDays()
    {
        var (db, connection, _, _, profile) = await TestDbContextFactory.CreateSeededTestContextAsync();
        await using var _ = connection;
        var service = new EmotionalMemoryService(db);
        await service.SetConsentAsync(profile.Id, childConsent: true, enabled: true);
        await service.SetConsentAsync(profile.Id, childConsent: false, enabled: true);
        var today = ReportingTimeZone.GetToday();
        db.MoodEntries.AddRange(
            MoodOn(today, profile.Id),
            MoodOn(today.AddDays(-1), profile.Id));
        await db.SaveChangesAsync();

        var early = await service.GetSnapshotAsync(profile.Id);
        Assert.DoesNotContain("Worried", early.WeeklySummary);
        Assert.Contains("not enough information", early.WeeklySummary);

        db.MoodEntries.Add(MoodOn(today.AddDays(-2), profile.Id));
        await db.SaveChangesAsync();
        var supported = await service.GetSnapshotAsync(profile.Id);

        Assert.Contains("\"Worried\" was recorded on 3 different days", supported.WeeklySummary);
    }

    private static VoiceEmotionObservationRequest ValidObservation(string sessionId, string turnId) => new()
    {
        SessionId = sessionId,
        SourceTurnId = turnId,
        Origin = EmotionalObservationTypes.ExplicitSelfReport,
        State = "nervousness",
        EvidenceStrength = "strong",
        EvidenceQuality = "good",
        AnalysisQuality = "usable",
        Uncertainty = "low"
    };

    private static MoodEntry MoodOn(DateOnly date, int childProfileId) => new()
    {
        ChildProfileId = childProfileId,
        Mood = "Worried",
        CreatedAt = ReportingTimeZone.LocalStartToUtc(date).AddHours(12)
    };

    private static async Task<VoiceSession> AddChildSessionAsync(
        DotNet_Project.Data.ApplicationDbContext db,
        ApplicationUser child,
        ChildProfile profile)
    {
        var session = new VoiceSession
        {
            SessionId = Guid.NewGuid().ToString("N"),
            UserId = child.Id,
            ChildProfileId = profile.Id,
            VoiceMode = VoiceModes.ChildBuddy,
            PreferredLanguage = VoiceLanguages.English,
            ConversationId = $"conv-{Guid.NewGuid():N}",
            LiveKitRoomName = $"room-{Guid.NewGuid():N}",
            Status = VoiceSessionStatuses.Active
        };
        db.VoiceSessions.Add(session);
        await db.SaveChangesAsync();
        return session;
    }
}
