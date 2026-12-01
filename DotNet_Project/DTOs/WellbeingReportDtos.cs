using DotNet_Project.Services;

namespace DotNet_Project.DTOs;

/// <summary>
/// Unified half-open reporting period [StartDate, EndExclusiveDate) in the reporting timezone.
/// </summary>
public sealed record ReportingPeriod
{
    public DateOnly StartDate { get; init; }
    public DateOnly EndDate { get; init; }
    public DateOnly EndExclusiveDate => EndDate.AddDays(1);
    public string TimeZoneId { get; init; } = ReportingTimeZone.DefaultTimeZoneId;
    public string PeriodKind { get; init; } = "Custom";
    public string PeriodId => $"{PeriodKind}:{StartDate:yyyy-MM-dd}:{EndDate:yyyy-MM-dd}:{TimeZoneId}";

    public DateTime StartUtcInclusive => ReportingTimeZone.LocalStartToUtc(StartDate);
    public DateTime EndUtcExclusive => ReportingTimeZone.LocalStartToUtc(EndExclusiveDate);

    public int TotalDays => EndDate.DayNumber - StartDate.DayNumber + 1;

    public static ReportingPeriod ForSingleDay(DateOnly date) => new()
    {
        StartDate = date,
        EndDate = date,
        PeriodKind = "SingleDay"
    };

    public static ReportingPeriod ForRollingSevenDays(DateOnly endDate) => new()
    {
        StartDate = endDate.AddDays(-6),
        EndDate = endDate,
        PeriodKind = "RollingSevenDays"
    };

    public static ReportingPeriod ForCalendarWeek(DateOnly anyDateInWeek)
    {
        var offset = ((int)anyDateInWeek.DayOfWeek - (int)DayOfWeek.Monday + 7) % 7;
        var monday = anyDateInWeek.AddDays(-offset);
        return new ReportingPeriod
        {
            StartDate = monday,
            EndDate = monday.AddDays(6),
            PeriodKind = "CalendarWeek"
        };
    }

    public static ReportingPeriod ForRange(DateOnly startDate, DateOnly endDate, string periodKind = "Custom")
    {
        if (endDate < startDate)
        {
            throw new ArgumentException("EndDate cannot be earlier than StartDate.", nameof(endDate));
        }

        return new ReportingPeriod
        {
            StartDate = startDate,
            EndDate = endDate,
            PeriodKind = periodKind
        };
    }
}

public sealed class ChildProfileReportSummary
{
    public int ChildProfileId { get; init; }
    public string ChildName { get; init; } = string.Empty;
    public DateOnly DateOfBirth { get; init; }
    public int CalculatedAge { get; init; }
    public bool IsSupportedChildAge { get; init; }
    public bool IsAdultOrOutOfRange { get; init; }
    public string ProfileClassification { get; init; } = "Child";
    public string? GradeOrAgeGroup { get; init; }
    public string PreferredPronoun { get; init; } = "they/them";
}

public sealed class WellbeingDataCoverage
{
    public int MoodCheckIns { get; init; }
    public int JournalEntries { get; init; }
    public int Assessments { get; init; }
    public int RelaxationSessions { get; init; }
    public int TotalRecords => MoodCheckIns + JournalEntries + Assessments + RelaxationSessions;
    public int EmotionalRecords => MoodCheckIns + JournalEntries + Assessments;
    public bool HasAnyData => TotalRecords > 0;
    public bool IsSufficientForPatterns { get; init; }
    public List<string> MissingSources { get; init; } = new();
    public DateTime? LatestMoodUtc { get; init; }
    public DateTime? LatestJournalUtc { get; init; }
    public DateTime? LatestAssessmentUtc { get; init; }
    public DateTime? LatestRelaxationUtc { get; init; }
}

public sealed class MoodStatistics
{
    public int TotalCheckIns { get; init; }
    public Dictionary<string, int> CategoryCounts { get; init; } = new(StringComparer.OrdinalIgnoreCase);
    public Dictionary<DateOnly, Dictionary<string, int>> DailyDistribution { get; init; } = new();
    public List<DateOnly> CheckInDates { get; init; } = new();
    public bool HasMissingData => TotalCheckIns == 0;
    public string? TrendSummary { get; init; }
}

public sealed class JournalStatistics
{
    public int TotalEntries { get; init; }
    public List<DateOnly> EntryDates { get; init; } = new();
    public Dictionary<string, int> SelfReportedEmotions { get; init; } = new(StringComparer.OrdinalIgnoreCase);
    public Dictionary<string, int> AiSentimentCounts { get; init; } = new(StringComparer.OrdinalIgnoreCase);
    public Dictionary<string, int> EmotionIndicatorCounts { get; init; } = new(StringComparer.OrdinalIgnoreCase);
    public bool HasMissingData => TotalEntries == 0;
    public string SentimentNote { get; init; } = "AI-generated journal sentiment is reflective metadata only, not a clinical finding.";
}

public sealed class AssessmentStatistics
{
    public int CompletedCount { get; init; }
    public List<DateOnly> AssessmentDates { get; init; } = new();
    public List<string> AssessmentTypes { get; init; } = new();
    public int? LatestAssessmentId { get; init; }
    public DateOnly? LatestAssessmentDate { get; init; }
    public string? LatestOverallPattern { get; init; }
    public bool HasMissingData => CompletedCount == 0;
}

public sealed class ActivityStatistics
{
    public int TotalCompletedSessions { get; init; }
    public Dictionary<string, int> CategoryCounts { get; init; } = new(StringComparer.OrdinalIgnoreCase);
    public List<DateOnly> ActivityDates { get; init; } = new();
    public bool HasMissingData => TotalCompletedSessions == 0;
}

public sealed class WellbeingReportData
{
    public string ContractVersion { get; init; } = "1.0";
    public ChildProfileReportSummary ChildProfile { get; init; } = new();
    public ReportingPeriod ReportingPeriod { get; init; } = new();
    public WellbeingDataCoverage DataCoverage { get; init; } = new();
    public MoodStatistics Mood { get; init; } = new();
    public JournalStatistics Journal { get; init; } = new();
    public AssessmentStatistics Assessment { get; init; } = new();
    public ActivityStatistics Activity { get; init; } = new();
    public ConversationStatistics Conversation { get; init; } = new();
    public List<EvidenceRecordItem> EvidenceRecords { get; init; } = new();
    public List<string> Limitations { get; init; } = new();
}
