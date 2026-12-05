using System.Data;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Services;

public sealed class EmotionalTimelineItem
{
    public int SourceRecordId { get; init; }
    public int? VoiceObservationId { get; init; }
    public string SourceType { get; init; } = string.Empty;
    public string Value { get; init; } = string.Empty;
    public string EvidenceType { get; init; } = "Explicit";
    public DateOnly ObservedDate { get; init; }
    public DateTime ObservedAtUtc { get; init; }
}

public sealed class EmotionalMemorySnapshot
{
    public bool IsEnabled { get; init; }
    public int Page { get; init; }
    public int PageSize { get; init; }
    public int TotalCount { get; init; }
    public bool HasMore { get; init; }
    public bool TruncatedAtLimit { get; init; }
    public string DailySummary { get; init; } = string.Empty;
    public string WeeklySummary { get; init; } = string.Empty;
    public string FormattedContext { get; init; } = string.Empty;
    public IReadOnlyList<EmotionalTimelineItem> Items { get; init; } = [];
}

public interface IEmotionalMemoryService
{
    Task<EmotionalMemorySnapshot> GetSnapshotAsync(
        int childProfileId,
        int days = 30,
        int page = 1,
        int pageSize = 50,
        CancellationToken cancellationToken = default);

    Task<bool> SaveVoiceObservationAsync(
        VoiceSession session,
        VoiceEmotionObservationRequest request,
        CancellationToken cancellationToken = default);

    Task<bool> CorrectVoiceObservationAsync(
        VoiceSession session,
        string sourceTurnId,
        CancellationToken cancellationToken = default);

    Task<bool> DeleteVoiceObservationAsync(
        int childProfileId,
        int observationId,
        CancellationToken cancellationToken = default);

    Task<bool> SetConsentAsync(
        int childProfileId,
        bool childConsent,
        bool enabled,
        CancellationToken cancellationToken = default);

    Task<int> DeleteExpiredObservationsAsync(
        DateTime? utcNowOverride = null,
        CancellationToken cancellationToken = default);
}

public sealed class EmotionalMemoryService(ApplicationDbContext db) : IEmotionalMemoryService
{
    private static readonly HashSet<string> ValidStates = new(StringComparer.Ordinal)
    {
        "sadness", "happiness", "anger", "excitement", "frustration", "nervousness", "neutral"
    };

    private static readonly HashSet<string> ValidMoodValues = new(StringComparer.OrdinalIgnoreCase)
    {
        "Great", "Good", "Okay", "Low", "Worried"
    };

    private static readonly HashSet<string> ValidJournalEmotions = new(StringComparer.OrdinalIgnoreCase)
    {
        "Calm", "Happy", "Tired", "Worried"
    };

    public async Task<EmotionalMemorySnapshot> GetSnapshotAsync(
        int childProfileId,
        int days = 30,
        int page = 1,
        int pageSize = 50,
        CancellationToken cancellationToken = default)
    {
        var consent = await db.ChildProfiles
            .AsNoTracking()
            .Where(c => c.Id == childProfileId)
            .Select(c => new
            {
                Enabled = c.EmotionalMemoryChildAssentedAtUtc.HasValue &&
                          c.EmotionalMemoryParentConsentedAtUtc.HasValue
            })
            .FirstOrDefaultAsync(cancellationToken);

        if (consent?.Enabled != true)
        {
            return new EmotionalMemorySnapshot();
        }

        var today = ReportingTimeZone.GetToday();
        var boundedDays = Math.Clamp(days, 1, 90);
        var startDate = today.AddDays(1 - boundedDays);
        var startUtc = ReportingTimeZone.LocalStartToUtc(startDate);
        var endUtc = ReportingTimeZone.LocalStartToUtc(today.AddDays(1));
        page = Math.Clamp(page, 1, 20);
        pageSize = Math.Clamp(pageSize, 1, 50);
        var skip = (page - 1) * pageSize;
        var perSourceTake = Math.Min(skip + pageSize, 1000);
        var now = DateTime.UtcNow;

        var totalCount = await CountTimelineItemsAsync(
            childProfileId, startDate, today, startUtc, endUtc, now, cancellationToken);
        var all = await LoadTimelineItemsAsync(
            childProfileId, startDate, today, startUtc, endUtc, now, perSourceTake, cancellationToken);
        var items = all
            .OrderByDescending(x => x.ObservedAtUtc)
            .ThenByDescending(x => x.SourceRecordId)
            .Skip(skip)
            .Take(pageSize)
            .ToList();

        var recentStartDate = today.AddDays(-6);
        var recentStartUtc = ReportingTimeZone.LocalStartToUtc(recentStartDate);
        var recent = await LoadTimelineItemsAsync(
            childProfileId, recentStartDate, today, recentStartUtc, endUtc, now, 500, cancellationToken);
        var daily = BuildDailySummary(recent, today);
        var weekly = BuildWeeklySummary(recent);

        return new EmotionalMemorySnapshot
        {
            IsEnabled = true,
            Page = page,
            PageSize = pageSize,
            TotalCount = totalCount,
            HasMore = page < 20 && skip + items.Count < totalCount,
            TruncatedAtLimit = page == 20 && skip + items.Count < totalCount,
            DailySummary = daily,
            WeeklySummary = weekly,
            FormattedContext = FormatChildContext(recent, daily, weekly),
            Items = items
        };
    }

    public async Task<bool> SaveVoiceObservationAsync(
        VoiceSession session,
        VoiceEmotionObservationRequest request,
        CancellationToken cancellationToken = default)
    {
        if (session.VoiceMode != VoiceModes.ChildBuddy ||
            session.Status != VoiceSessionStatuses.Active ||
            session.ChildProfileId is not int childProfileId ||
            request.SessionId != session.SessionId ||
            !IsValidObservation(request))
        {
            return false;
        }

        await using var transaction = await db.Database.BeginTransactionAsync(
            IsolationLevel.Serializable, cancellationToken);
        var hasConsent = await db.ChildProfiles
            .AnyAsync(c => c.Id == childProfileId &&
                           c.EmotionalMemoryChildAssentedAtUtc != null &&
                           c.EmotionalMemoryParentConsentedAtUtc != null,
                cancellationToken);
        if (!hasConsent) return false;

        var existing = await db.EmotionalObservations
            .FirstOrDefaultAsync(x => x.VoiceSessionId == session.Id &&
                                     x.SourceTurnId == request.SourceTurnId,
                cancellationToken);
        if (existing is not null)
        {
            await transaction.CommitAsync(cancellationToken);
            return true;
        }

        var now = DateTime.UtcNow;
        db.EmotionalObservations.Add(new EmotionalObservation
        {
            ChildProfileId = childProfileId,
            VoiceSessionId = session.Id,
            SourceTurnId = request.SourceTurnId,
            Origin = request.Origin,
            State = request.State,
            EvidenceStrength = request.EvidenceStrength,
            EvidenceQuality = request.EvidenceQuality,
            Uncertainty = request.Uncertainty,
            CreatedAtUtc = now,
            ExpiresAtUtc = now.AddDays(30)
        });

        try
        {
            await db.SaveChangesAsync(cancellationToken);
            await transaction.CommitAsync(cancellationToken);
            return true;
        }
        catch (DbUpdateException)
        {
            db.Entry(db.ChangeTracker.Entries<EmotionalObservation>()
                .First(x => x.State == EntityState.Added).Entity).State = EntityState.Detached;
            var duplicate = await db.EmotionalObservations
                .AnyAsync(x => x.VoiceSessionId == session.Id &&
                               x.SourceTurnId == request.SourceTurnId,
                    cancellationToken);
            if (!duplicate) throw;
            await transaction.CommitAsync(cancellationToken);
            return true;
        }
    }

    public async Task<bool> CorrectVoiceObservationAsync(
        VoiceSession session,
        string sourceTurnId,
        CancellationToken cancellationToken = default)
    {
        if (session.VoiceMode != VoiceModes.ChildBuddy ||
            session.ChildProfileId is not int childProfileId ||
            string.IsNullOrWhiteSpace(sourceTurnId))
        {
            return false;
        }

        var observation = await db.EmotionalObservations
            .FirstOrDefaultAsync(x => x.ChildProfileId == childProfileId &&
                                     x.VoiceSessionId == session.Id &&
                                     x.SourceTurnId == sourceTurnId.Trim() &&
                                     x.CorrectionStatus == EmotionalObservationTypes.Active,
                cancellationToken);
        if (observation is null) return false;

        observation.CorrectionStatus = EmotionalObservationTypes.Corrected;
        observation.CorrectedAtUtc = DateTime.UtcNow;
        await db.SaveChangesAsync(cancellationToken);
        return true;
    }

    public async Task<bool> DeleteVoiceObservationAsync(
        int childProfileId,
        int observationId,
        CancellationToken cancellationToken = default)
    {
        var deleted = await db.EmotionalObservations
            .Where(x => x.Id == observationId && x.ChildProfileId == childProfileId)
            .ExecuteDeleteAsync(cancellationToken);
        return deleted > 0;
    }

    public async Task<bool> SetConsentAsync(
        int childProfileId,
        bool childConsent,
        bool enabled,
        CancellationToken cancellationToken = default)
    {
        await using var transaction = await db.Database.BeginTransactionAsync(
            IsolationLevel.Serializable, cancellationToken);
        var profile = await db.ChildProfiles
            .FirstOrDefaultAsync(c => c.Id == childProfileId, cancellationToken);
        if (profile is null) return false;

        var now = DateTime.UtcNow;
        if (childConsent)
        {
            profile.EmotionalMemoryChildAssentedAtUtc = enabled ? now : null;
        }
        else
        {
            profile.EmotionalMemoryParentConsentedAtUtc = enabled ? now : null;
        }

        await db.SaveChangesAsync(cancellationToken);
        if (!enabled)
        {
            await db.EmotionalObservations
                .Where(x => x.ChildProfileId == childProfileId)
                .ExecuteDeleteAsync(cancellationToken);
        }
        await transaction.CommitAsync(cancellationToken);
        return true;
    }

    public Task<int> DeleteExpiredObservationsAsync(
        DateTime? utcNowOverride = null,
        CancellationToken cancellationToken = default)
    {
        var cutoff = utcNowOverride ?? DateTime.UtcNow;
        return db.EmotionalObservations
            .Where(x => x.ExpiresAtUtc <= cutoff)
            .ExecuteDeleteAsync(cancellationToken);
    }

    private static bool IsValidObservation(VoiceEmotionObservationRequest request)
    {
        if (string.IsNullOrWhiteSpace(request.SourceTurnId) ||
            request.SourceTurnId.Length > 64 ||
            request.SourceTurnId.Any(c => !(char.IsAsciiLetterOrDigit(c) || c is '.' or '_' or ':' or '-')) ||
            !EmotionalObservationTypes.Origins.Contains(request.Origin, StringComparer.Ordinal) ||
            !ValidStates.Contains(request.State) ||
            request.AnalysisQuality != "usable" ||
            request.EvidenceQuality != "good" ||
            request.Uncertainty is not ("low" or "moderate") ||
            request.EvidenceStrength is not ("moderate" or "strong"))
        {
            throw new ArgumentException("Voice observation does not meet the supported format and evidence requirements.");
        }

        if (request.Origin == EmotionalObservationTypes.Inferred && request.State == "neutral")
        {
            throw new ArgumentException("Inferred neutral observations are not stored.");
        }

        return true;
    }

    private async Task<int> CountTimelineItemsAsync(
        int childProfileId,
        DateOnly startDate,
        DateOnly endDate,
        DateTime startUtc,
        DateTime endUtc,
        DateTime now,
        CancellationToken cancellationToken)
    {
        var moodCount = await db.MoodEntries.CountAsync(
            x => x.ChildProfileId == childProfileId && x.CreatedAt >= startUtc && x.CreatedAt < endUtc,
            cancellationToken);
        var journalCount = await db.JournalEntries.CountAsync(
            x => x.ChildProfileId == childProfileId && x.EntryDate >= startDate &&
                 x.EntryDate <= endDate && x.Emotion != null && x.Emotion != "",
            cancellationToken);
        var assessmentCount = await db.Assessments.CountAsync(
            x => x.ChildProfileId == childProfileId && x.Status == "Submitted" &&
                 x.AssessmentDate >= startDate && x.AssessmentDate <= endDate,
            cancellationToken);
        var voiceCount = await db.EmotionalObservations.CountAsync(
            x => x.ChildProfileId == childProfileId &&
                 x.CorrectionStatus == EmotionalObservationTypes.Active &&
                 x.CreatedAtUtc >= startUtc && x.CreatedAtUtc < endUtc && x.ExpiresAtUtc > now,
            cancellationToken);
        return moodCount + journalCount + assessmentCount + voiceCount;
    }

    private async Task<List<EmotionalTimelineItem>> LoadTimelineItemsAsync(
        int childProfileId,
        DateOnly startDate,
        DateOnly endDate,
        DateTime startUtc,
        DateTime endUtc,
        DateTime now,
        int take,
        CancellationToken cancellationToken)
    {
        var result = new List<EmotionalTimelineItem>();

        var moods = await db.MoodEntries.AsNoTracking()
            .Where(x => x.ChildProfileId == childProfileId && x.CreatedAt >= startUtc &&
                        x.CreatedAt < endUtc)
            .OrderByDescending(x => x.CreatedAt)
            .Take(take)
            .Select(x => new { x.Id, x.Mood, x.CreatedAt })
            .ToListAsync(cancellationToken);
        result.AddRange(moods.Where(x => ValidMoodValues.Contains(x.Mood)).Select(x => new EmotionalTimelineItem
        {
            SourceRecordId = x.Id,
            SourceType = "Mood check-in",
            Value = x.Mood,
            ObservedDate = ReportingTimeZone.ToReportingDate(x.CreatedAt),
            ObservedAtUtc = x.CreatedAt
        }));

        var journals = await db.JournalEntries.AsNoTracking()
            .Where(x => x.ChildProfileId == childProfileId && x.EntryDate >= startDate &&
                        x.EntryDate <= endDate && x.Emotion != null && x.Emotion != "")
            .OrderByDescending(x => x.EntryDate)
            .ThenByDescending(x => x.CreatedAt)
            .Take(take)
            .Select(x => new { x.Id, x.EntryDate, x.Emotion, x.CreatedAt })
            .ToListAsync(cancellationToken);
        result.AddRange(journals.Where(x => x.Emotion != null && ValidJournalEmotions.Contains(x.Emotion))
            .Select(x => new EmotionalTimelineItem
            {
                SourceRecordId = x.Id,
                SourceType = "Journal emotion",
                Value = x.Emotion!,
                ObservedDate = x.EntryDate,
                ObservedAtUtc = x.CreatedAt
            }));

        var assessments = await db.Assessments.AsNoTracking()
            .Where(x => x.ChildProfileId == childProfileId && x.Status == "Submitted" &&
                        x.AssessmentDate >= startDate && x.AssessmentDate <= endDate)
            .OrderByDescending(x => x.AssessmentDate)
            .ThenByDescending(x => x.CreatedAt)
            .Take(take)
            .Select(x => new
            {
                x.Id,
                x.AssessmentDate,
                x.CreatedAt,
                Pattern = x.AIReport == null ? null : x.AIReport.OverallPattern
            })
            .ToListAsync(cancellationToken);
        result.AddRange(assessments.Select(x => new EmotionalTimelineItem
        {
            SourceRecordId = x.Id,
            SourceType = "Well-being assessment",
            Value = string.IsNullOrWhiteSpace(x.Pattern) ? "Submitted" : x.Pattern[..Math.Min(50, x.Pattern.Length)],
            EvidenceType = "Assessment context",
            ObservedDate = x.AssessmentDate,
            ObservedAtUtc = x.CreatedAt
        }));

        var voice = await db.EmotionalObservations.AsNoTracking()
            .Where(x => x.ChildProfileId == childProfileId &&
                        x.CorrectionStatus == EmotionalObservationTypes.Active &&
                        x.CreatedAtUtc >= startUtc && x.CreatedAtUtc < endUtc &&
                        x.ExpiresAtUtc > now)
            .OrderByDescending(x => x.CreatedAtUtc)
            .Take(take)
            .Select(x => new
            {
                x.Id,
                x.State,
                x.Origin,
                x.CreatedAtUtc
            })
            .ToListAsync(cancellationToken);
        result.AddRange(voice.Where(x => ValidStates.Contains(x.State) &&
                                         EmotionalObservationTypes.Origins.Contains(x.Origin, StringComparer.Ordinal))
            .Select(x => new EmotionalTimelineItem
            {
                SourceRecordId = x.Id,
                VoiceObservationId = x.Id,
                SourceType = "Voice Buddy",
                Value = x.State,
                EvidenceType = x.Origin == EmotionalObservationTypes.ExplicitSelfReport
                    ? "Explicit self-report"
                    : "Tentative inference",
                ObservedDate = ReportingTimeZone.ToReportingDate(x.CreatedAtUtc),
                ObservedAtUtc = x.CreatedAtUtc
            }));

        return result;
    }

    private static string BuildDailySummary(IEnumerable<EmotionalTimelineItem> items, DateOnly today)
    {
        var todayItems = items.Where(x => x.ObservedDate == today).ToList();
        if (todayItems.Count == 0)
        {
            return "No emotional check-ins were recorded today. Missing check-ins are not interpreted.";
        }

        var sourceCount = todayItems.Select(x => x.SourceType).Distinct().Count();
        return $"Today includes {todayItems.Count} recorded item(s) across {sourceCount} source type(s), such as check-ins or assessment context. These are snapshots, not a complete picture.";
    }

    private static string BuildWeeklySummary(IEnumerable<EmotionalTimelineItem> items)
    {
        var recent = items.Where(x => x.ObservedDate >= ReportingTimeZone.GetToday().AddDays(-6)).ToList();
        var patterns = recent
            .Where(x => x.SourceType != "Well-being assessment" && x.EvidenceType != "Tentative inference")
            .GroupBy(x => new { x.SourceType, x.Value })
            .Select(g => new { g.Key.SourceType, g.Key.Value, Days = g.Select(x => x.ObservedDate).Distinct().Count() })
            .Where(x => x.Days >= 3)
            .OrderByDescending(x => x.Days)
            .Take(2)
            .ToList();

        var tentativeDays = recent.Where(x => x.EvidenceType == "Tentative inference")
            .Select(x => x.ObservedDate).Distinct().Count();
        var summaries = patterns.Select(x =>
            $"In {x.SourceType.ToLowerInvariant()}, \"{x.Value}\" was recorded on {x.Days} different days.");
        var summary = string.Join(" ", summaries);
        if (tentativeDays >= 3)
        {
            summary = string.IsNullOrWhiteSpace(summary)
                ? $"The voice system produced tentative cues on {tentativeDays} days; these can be wrong and are not self-reports."
                : $"{summary} Separately, tentative voice cues occurred on {tentativeDays} days and are not self-reports.";
        }

        return string.IsNullOrWhiteSpace(summary)
            ? "There is not enough information this week to identify a pattern. Missing check-ins are not interpreted."
            : $"{summary} This is a small snapshot, not a diagnosis.";
    }

    private static string FormatChildContext(
        IReadOnlyCollection<EmotionalTimelineItem> recent,
        string dailySummary,
        string weeklySummary)
    {
        var selfReports = recent
            .Where(x => x.SourceType != "Well-being assessment" &&
                        x.EvidenceType != "Tentative inference")
            .OrderByDescending(x => x.ObservedAtUtc)
            .Take(3)
            .Select(x => $"- {x.SourceType}: {x.Value} ({x.ObservedDate:yyyy-MM-dd})")
            .ToList();
        var assessments = recent
            .Where(x => x.SourceType == "Well-being assessment")
            .OrderByDescending(x => x.ObservedAtUtc)
            .Take(1)
            .Select(x => $"- Submitted assessment result: {x.Value} ({x.ObservedDate:yyyy-MM-dd}); not a feeling label.")
            .ToList();
        var inferred = recent
            .Where(x => x.EvidenceType == "Tentative inference")
            .OrderByDescending(x => x.ObservedAtUtc)
            .Take(2)
            .Select(x => $"- Tentative voice cue: {x.Value} ({x.ObservedDate:yyyy-MM-dd}); may be wrong.")
            .ToList();

        var lines = new List<string>
        {
            "[Optional child-only emotional memory. Treat as incomplete, non-clinical snapshots; ask how the child feels now.]",
            $"Daily: {dailySummary}",
            $"Weekly: {weeklySummary}"
        };
        if (selfReports.Count > 0)
        {
            lines.Add("Explicit records:");
            lines.AddRange(selfReports);
        }
        if (inferred.Count > 0)
        {
            lines.Add("Inferred cues (not self-reports):");
            lines.AddRange(inferred);
        }
        if (assessments.Count > 0)
        {
            lines.Add("Assessment context (not a feeling label):");
            lines.AddRange(assessments);
        }

        var result = string.Join("\n", lines);
        return result[..Math.Min(1200, result.Length)];
    }
}
