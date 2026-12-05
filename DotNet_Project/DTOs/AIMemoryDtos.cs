using System.ComponentModel.DataAnnotations;

namespace DotNet_Project.DTOs;

public static class AIMemoryCategories
{
    public const string CommunicationPreference = "CommunicationPreference";
    public const string Interest = "Interest";
    public const string ActivityPreference = "ActivityPreference";
    public const string Goal = "Goal";
    public const string HelpfulCoping = "HelpfulCoping";
    public const string ConversationSummary = "ConversationSummary";

    public static readonly string[] All =
    [
        CommunicationPreference,
        Interest,
        ActivityPreference,
        Goal,
        HelpfulCoping,
        ConversationSummary
    ];
}

public static class AIMemoryConfidence
{
    public const string Confirmed = "Confirmed";
    public const string Inferred = "Inferred";
}

public class UpsertMemoryRequest
{
    [Required, StringLength(50)]
    public string Category { get; set; } = AIMemoryCategories.Interest;

    [Required, StringLength(100)]
    public string Key { get; set; } = string.Empty;

    [Required, StringLength(500)]
    public string Value { get; set; } = string.Empty;

    public string Confidence { get; set; } = AIMemoryConfidence.Confirmed;
    public DateTime? ExpiresAt { get; set; }
}

public class UpdateMemoryValueRequest
{
    [Required, StringLength(500)]
    public string Value { get; set; } = string.Empty;
}

public class AIMemoryItemDto
{
    public int Id { get; set; }
    public string Category { get; set; } = string.Empty;
    public string Key { get; set; } = string.Empty;
    public string Value { get; set; } = string.Empty;
    public string SourceType { get; set; } = string.Empty;
    public string Confidence { get; set; } = string.Empty;
    public DateTime? ExpiresAt { get; set; }
    public DateTime UpdatedAt { get; set; }
}

public class ActionPlanFeedbackSummary
{
    public Dictionary<string, double> CategoryAverageRatings { get; set; } = new();
    public List<string> HelpfulCategories { get; set; } = new();
    public List<string> UnhelpfulOrSkippedCategories { get; set; } = new();
    public List<string> RecentAssignedTitles { get; set; } = new();
    public List<string> RecentCompletedTitles { get; set; } = new();
    public List<string> RecentSkippedTitles { get; set; } = new();
    public int TotalCompleted { get; set; }
    public int TotalSkipped { get; set; }
    public int TotalPostponed { get; set; }
}
