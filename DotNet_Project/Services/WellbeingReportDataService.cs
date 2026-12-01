using System.Text.Json;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Services;

public interface IWellbeingReportDataService
{
    Task<WellbeingReportData?> GetReportDataAsync(
        int childProfileId,
        ReportingPeriod period,
        CancellationToken cancellationToken = default);

    Task<WellbeingReportData?> GetParentReportDataAsync(
        string parentUserId,
        int childProfileId,
        ReportingPeriod period,
        CancellationToken cancellationToken = default);
}

/// <summary>
/// Single shared aggregation service for all parent and child wellbeing reports.
/// Uses half-open UTC boundaries [StartUtcInclusive, EndUtcExclusive) derived from ReportingPeriod.
/// </summary>
public class WellbeingReportDataService(ApplicationDbContext db) : IWellbeingReportDataService
{
    public const int MinimumRecordsForPatterns = 3;

    public async Task<WellbeingReportData?> GetParentReportDataAsync(
        string parentUserId,
        int childProfileId,
        ReportingPeriod period,
        CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(parentUserId))
        {
            return null;
        }

        var ownsChild = await db.ChildProfiles
            .AsNoTracking()
            .AnyAsync(c => c.Id == childProfileId && c.ParentUserId == parentUserId, cancellationToken);

        if (!ownsChild)
        {
            return null;
        }

        return await GetReportDataAsync(childProfileId, period, cancellationToken);
    }

    public async Task<WellbeingReportData?> GetReportDataAsync(
        int childProfileId,
        ReportingPeriod period,
        CancellationToken cancellationToken = default)
    {
        var child = await db.ChildProfiles
            .AsNoTracking()
            .FirstOrDefaultAsync(c => c.Id == childProfileId, cancellationToken);

        if (child is null)
        {
            return null;
        }

        var startUtc = period.StartUtcInclusive;
        var endExclusiveUtc = period.EndUtcExclusive;

        // 1. MoodEntries (half-open UTC interval)
        var moods = await db.MoodEntries
            .AsNoTracking()
            .Where(m => m.ChildProfileId == childProfileId &&
                        m.CreatedAt >= startUtc &&
                        m.CreatedAt < endExclusiveUtc)
            .Select(m => new { m.Id, m.Mood, m.CreatedAt })
            .ToListAsync(cancellationToken);

        var moodCategoryCounts = moods
            .GroupBy(m => m.Mood, StringComparer.OrdinalIgnoreCase)
            .ToDictionary(g => g.Key, g => g.Count(), StringComparer.OrdinalIgnoreCase);

        var dailyMoodDist = new Dictionary<DateOnly, Dictionary<string, int>>();
        foreach (var m in moods)
        {
            var localDate = ReportingTimeZone.ToReportingDate(m.CreatedAt);
            if (!dailyMoodDist.TryGetValue(localDate, out var dayMap))
            {
                dayMap = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
                dailyMoodDist[localDate] = dayMap;
            }
            dayMap[m.Mood] = dayMap.GetValueOrDefault(m.Mood) + 1;
        }

        var moodDates = dailyMoodDist.Keys.OrderBy(d => d).ToList();
        var latestMoodUtc = moods.Count > 0 ? moods.Max(m => m.CreatedAt) : (DateTime?)null;

        // 2. JournalEntries + JournalSentimentAnalyses (projected without raw journal text)
        var journals = await db.JournalEntries
            .AsNoTracking()
            .Where(j => j.ChildProfileId == childProfileId &&
                        j.EntryDate >= period.StartDate &&
                        j.EntryDate < period.EndExclusiveDate)
            .OrderBy(j => j.EntryDate)
            .Select(j => new
            {
                j.Id,
                j.EntryDate,
                j.CreatedAt,
                j.Emotion,
                Sentiment = j.SentimentAnalysis != null ? j.SentimentAnalysis.Sentiment : null,
                EmotionIndicators = j.SentimentAnalysis != null ? j.SentimentAnalysis.EmotionIndicators : null
            })
            .ToListAsync(cancellationToken);

        var selfEmotions = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        var sentimentCounts = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        var emotionIndicators = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);

        foreach (var j in journals)
        {
            if (!string.IsNullOrWhiteSpace(j.Emotion))
            {
                selfEmotions[j.Emotion] = selfEmotions.GetValueOrDefault(j.Emotion) + 1;
            }
            if (!string.IsNullOrWhiteSpace(j.Sentiment))
            {
                sentimentCounts[j.Sentiment] = sentimentCounts.GetValueOrDefault(j.Sentiment) + 1;
            }
            if (!string.IsNullOrWhiteSpace(j.EmotionIndicators))
            {
                try
                {
                    var emos = JsonSerializer.Deserialize<List<string>>(j.EmotionIndicators);
                    if (emos is not null)
                    {
                        foreach (var emo in emos)
                        {
                            if (!string.IsNullOrWhiteSpace(emo))
                            {
                                emotionIndicators[emo] = emotionIndicators.GetValueOrDefault(emo) + 1;
                            }
                        }
                    }
                }
                catch (JsonException)
                {
                    // Ignore malformed stored JSON
                }
            }
        }

        var journalDates = journals.Select(j => j.EntryDate).Distinct().OrderBy(d => d).ToList();
        var latestJournalUtc = journals.Count > 0 ? journals.Max(j => j.CreatedAt) : (DateTime?)null;

        // 3. Submitted Assessments
        var assessments = await db.Assessments
            .AsNoTracking()
            .Where(a => a.ChildProfileId == childProfileId &&
                        a.Status == "Submitted" &&
                        a.AssessmentDate >= period.StartDate &&
                        a.AssessmentDate < period.EndExclusiveDate)
            .OrderByDescending(a => a.AssessmentDate)
            .ThenByDescending(a => a.CreatedAt)
            .Select(a => new
            {
                a.Id,
                a.AssessmentDate,
                a.CreatedAt,
                OverallPattern = a.AIReport != null ? a.AIReport.OverallPattern : null
            })
            .ToListAsync(cancellationToken);

        var assessmentDates = assessments.Select(a => a.AssessmentDate).Distinct().OrderBy(d => d).ToList();
        var latestAssessment = assessments.FirstOrDefault();
        var latestAssessmentUtc = assessments.Count > 0 ? assessments.Max(a => a.CreatedAt) : (DateTime?)null;

        // 4. Completed ExerciseSessions (half-open UTC interval)
        var exercises = await db.ExerciseSessions
            .AsNoTracking()
            .Where(e => e.ChildProfileId == childProfileId &&
                        e.WasCompleted &&
                        e.CompletedAt >= startUtc &&
                        e.CompletedAt < endExclusiveUtc)
            .Select(e => new { e.Id, e.ExerciseType, e.CompletedAt })
            .ToListAsync(cancellationToken);

        var activityCounts = exercises
            .GroupBy(e => e.ExerciseType, StringComparer.OrdinalIgnoreCase)
            .ToDictionary(g => g.Key, g => g.Count(), StringComparer.OrdinalIgnoreCase);

        var activityDates = exercises
            .Select(e => ReportingTimeZone.ToReportingDate(e.CompletedAt))
            .Distinct()
            .OrderBy(d => d)
            .ToList();

        var latestRelaxationUtc = exercises.Count > 0 ? exercises.Max(e => e.CompletedAt) : (DateTime?)null;

        // Child Buddy conversations (typed and spoken). Only aggregate signals leave this block.
        var childMessages = await db.ChatMessages
            .AsNoTracking()
            .Where(m => m.ChildProfileId == childProfileId &&
                        m.Sender == "child" &&
                        m.CreatedAt >= startUtc &&
                        m.CreatedAt < endExclusiveUtc)
            .Select(m => new { m.ConversationId, m.Message })
            .ToListAsync(cancellationToken);

        var voiceSessionCount = await db.VoiceSessions
            .AsNoTracking()
            .CountAsync(s => s.ChildProfileId == childProfileId &&
                             s.VoiceMode == VoiceModes.ChildBuddy &&
                             s.TurnCount > 0 &&
                             s.StartedAt >= startUtc &&
                             s.StartedAt < endExclusiveUtc, cancellationToken);

        var conversation = ConversationSignalAnalyzer.Analyze(
            childMessages.Select(m => (m.ConversationId, m.Message)), voiceSessionCount);

        // 5. Coverage & Missing Data (missing != negative)
        var missingSources = new List<string>();
        if (moods.Count == 0) missingSources.Add("MoodEntries");
        if (journals.Count == 0) missingSources.Add("JournalEntries");
        if (assessments.Count == 0) missingSources.Add("Assessments");
        if (exercises.Count == 0) missingSources.Add("ExerciseSessions");

        var emotionalRecords = moods.Count + journals.Count + assessments.Count;
        var isSufficient = emotionalRecords >= MinimumRecordsForPatterns;

        var profileSummary = ChildProfilePolicy.BuildSummary(child, period.EndDate);
        var limitations = BuildLimitations(profileSummary, moods.Count, journals.Count, assessments.Count, exercises.Count, isSufficient);

        string? trendSummary = null;
        if (moods.Count >= MinimumRecordsForPatterns)
        {
            var topMood = moodCategoryCounts.OrderByDescending(kv => kv.Value).First();
            trendSummary = $"Most frequently recorded mood in this period: {topMood.Key} ({topMood.Value} of {moods.Count} check-ins).";
        }

        var evidenceRecords = new List<EvidenceRecordItem>(moods.Count + journals.Count + assessments.Count + exercises.Count);
        foreach (var m in moods)
        {
            evidenceRecords.Add(new EvidenceRecordItem
            {
                SourceType = EvidenceSourceType.MoodEntry,
                SourceId = m.Id.ToString(),
                Date = ReportingTimeZone.ToReportingDate(m.CreatedAt).ToString("yyyy-MM-dd"),
                Value = m.Mood
            });
        }
        foreach (var j in journals)
        {
            evidenceRecords.Add(new EvidenceRecordItem
            {
                SourceType = EvidenceSourceType.JournalEntry,
                SourceId = j.Id.ToString(),
                Date = j.EntryDate.ToString("yyyy-MM-dd"),
                Value = !string.IsNullOrWhiteSpace(j.Emotion) ? $"Recorded ({j.Emotion})" : "Recorded"
            });
        }
        foreach (var a in assessments)
        {
            evidenceRecords.Add(new EvidenceRecordItem
            {
                SourceType = EvidenceSourceType.Assessment,
                SourceId = a.Id.ToString(),
                Date = a.AssessmentDate.ToString("yyyy-MM-dd"),
                Value = a.OverallPattern ?? "Submitted"
            });
        }
        foreach (var e in exercises)
        {
            evidenceRecords.Add(new EvidenceRecordItem
            {
                SourceType = EvidenceSourceType.ExerciseSession,
                SourceId = e.Id.ToString(),
                Date = ReportingTimeZone.ToReportingDate(e.CompletedAt).ToString("yyyy-MM-dd"),
                Value = e.ExerciseType
            });
        }

        return new WellbeingReportData
        {
            ChildProfile = profileSummary,
            ReportingPeriod = period,
            DataCoverage = new WellbeingDataCoverage
            {
                MoodCheckIns = moods.Count,
                JournalEntries = journals.Count,
                Assessments = assessments.Count,
                RelaxationSessions = exercises.Count,
                IsSufficientForPatterns = isSufficient,
                MissingSources = missingSources,
                LatestMoodUtc = latestMoodUtc,
                LatestJournalUtc = latestJournalUtc,
                LatestAssessmentUtc = latestAssessmentUtc,
                LatestRelaxationUtc = latestRelaxationUtc
            },
            Mood = new MoodStatistics
            {
                TotalCheckIns = moods.Count,
                CategoryCounts = moodCategoryCounts,
                DailyDistribution = dailyMoodDist,
                CheckInDates = moodDates,
                TrendSummary = trendSummary
            },
            Journal = new JournalStatistics
            {
                TotalEntries = journals.Count,
                EntryDates = journalDates,
                SelfReportedEmotions = selfEmotions,
                AiSentimentCounts = sentimentCounts,
                EmotionIndicatorCounts = emotionIndicators
            },
            Assessment = new AssessmentStatistics
            {
                CompletedCount = assessments.Count,
                AssessmentDates = assessmentDates,
                AssessmentTypes = assessments.Count > 0 ? ["WellbeingQuestionnaire"] : [],
                LatestAssessmentId = latestAssessment?.Id,
                LatestAssessmentDate = latestAssessment?.AssessmentDate,
                LatestOverallPattern = latestAssessment?.OverallPattern
            },
            Activity = new ActivityStatistics
            {
                TotalCompletedSessions = exercises.Count,
                CategoryCounts = activityCounts,
                ActivityDates = activityDates
            },
            Conversation = conversation,
            EvidenceRecords = evidenceRecords,
            Limitations = limitations
        };
    }

    private static List<string> BuildLimitations(
        ChildProfileReportSummary profile,
        int moodCount,
        int journalCount,
        int assessmentCount,
        int relaxationCount,
        bool isSufficient)
    {
        var limitations = new List<string>();

        if (profile.IsAdultOrOutOfRange)
        {
            limitations.Add($"Profile age ({profile.CalculatedAge}) is outside the standard child/teen range ({ChildProfilePolicy.MinSupportedAge}–{ChildProfilePolicy.MaxSupportedAge}); interpret as an adult/demo profile.");
        }

        if (!isSufficient)
        {
            limitations.Add($"Only {moodCount + journalCount + assessmentCount} emotional check-in, journal, or assessment record(s) were recorded in this period; at least {MinimumRecordsForPatterns} are needed before describing multi-day patterns.");
        }

        if (moodCount == 0)
            limitations.Add("No mood check-ins were recorded in this period; mood information is unavailable.");
        if (journalCount == 0)
            limitations.Add("No journal entries were recorded in this period; journal reflection information is unavailable.");
        if (assessmentCount == 0)
            limitations.Add("No completed assessments were recorded in this period.");
        if (relaxationCount == 0)
            limitations.Add("No optional relaxation activities were completed in this period.");

        return limitations;
    }
}
