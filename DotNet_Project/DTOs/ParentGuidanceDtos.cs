namespace DotNet_Project.DTOs;

public sealed class ConversationStatistics
{
    public int ChildMessageCount { get; init; }
    public int ConversationCount { get; init; }
    public int VoiceSessionCount { get; init; }
    public Dictionary<string, int> ThemeCounts { get; init; } = new();
    public int ConcerningMessageCount { get; init; }
    public int ImmediateDangerMessageCount { get; init; }
}

/// <summary>Parent-safe input for guidance. No raw journal or chat text.</summary>
public sealed class ParentGuidanceEvidence
{
    public int ChildAge { get; init; }
    public string? AssessmentDate { get; init; }
    public string? AssessmentPattern { get; init; }
    public string? AssessmentSummary { get; init; }
    public List<string> Strengths { get; init; } = new();
    public List<string> AreasOfConcern { get; init; } = new();
    public List<string> ReportSuggestions { get; init; } = new();
    public Dictionary<string, int> MoodCounts { get; init; } = new();
    public Dictionary<string, int> JournalSentimentCounts { get; init; } = new();
    public Dictionary<string, int> ActivityCounts { get; init; } = new();
    public ConversationStatistics Conversations { get; init; } = new();
}

public sealed class ParentGuidanceContent
{
    public string Headline { get; set; } = string.Empty;
    public List<string> Observations { get; set; } = new();
    public List<string> WhatToDo { get; set; } = new();
    public List<string> WhatNotToDo { get; set; } = new();
    public string WhenToSeekHelp { get; set; } = string.Empty;
}

public sealed class ParentGuidanceDto
{
    public int ChildProfileId { get; init; }
    public DateTime GeneratedAt { get; init; }
    public bool IsAiGenerated { get; init; }
    public bool NeedsCheckInNow { get; init; }
    public ParentGuidanceContent Content { get; init; } = new();
    public ParentGuidanceEvidence Evidence { get; init; } = new();
}
