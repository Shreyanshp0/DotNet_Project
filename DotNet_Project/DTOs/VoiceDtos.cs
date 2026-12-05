using System.ComponentModel.DataAnnotations;

namespace DotNet_Project.DTOs;

public static class VoiceModes
{
    public const string ChildBuddy = "ChildBuddy";
    public const string ParentBuddy = "ParentBuddy";
    public static readonly string[] All = [ChildBuddy, ParentBuddy];
}

public static class VoiceLanguages
{
    public const string English = "English";
    public const string Hindi = "Hindi";
    public const string Hinglish = "Hinglish";
    public static readonly string[] All = [English, Hindi, Hinglish];
}

public static class VoiceSessionStatuses
{
    public const string Active = "Active";
    public const string Completed = "Completed";
    public const string Interrupted = "Interrupted";
    public const string Failed = "Failed";
    public const string Expired = "Expired";
    public static readonly string[] Endable = [Completed, Interrupted, Failed];
}

public static class VoiceEventTypes
{
    public static readonly string[] All =
    [
        "session_started",
        "user_connected",
        "assistant_connected",
        "microphone_enabled",
        "microphone_disabled",
        "connection_interrupted",
        "connection_restored",
        "safety_event",
        "session_error"
    ];
}

public class VoiceSessionRequest
{
    [Required]
    public string VoiceMode { get; set; } = VoiceModes.ChildBuddy;

    [Required]
    public string PreferredLanguage { get; set; } = VoiceLanguages.English;

    public int? ChildProfileId { get; set; }

    [StringLength(100)]
    public string? ConversationId { get; set; }
}

public class VoiceSessionResponse
{
    public string SessionId { get; set; } = string.Empty;
    public string ConversationId { get; set; } = string.Empty;
    public string LiveKitUrl { get; set; } = string.Empty;
    public string RoomName { get; set; } = string.Empty;
    public string Token { get; set; } = string.Empty;
    public DateTime ExpiresAt { get; set; }
    public string VoiceMode { get; set; } = string.Empty;
    public string PreferredLanguage { get; set; } = string.Empty;
    public string Status { get; set; } = VoiceSessionStatuses.Active;
}

public class VoiceLinkedChildDto
{
    public int ChildProfileId { get; set; }
    public string ChildFirstName { get; set; } = string.Empty;
    public int Age { get; set; }
}

public class VoiceActivityFeedbackDto
{
    public List<string> RecentCompletedTitles { get; set; } = new();
    public List<string> RecentSkippedTitles { get; set; } = new();
    public List<string> UnhelpfulOrSkippedCategories { get; set; } = new();
}

public class VoiceContextResponse
{
    public string SessionId { get; set; } = string.Empty;
    public string ConversationId { get; set; } = string.Empty;
    public string VoiceMode { get; set; } = string.Empty;
    public string PreferredLanguage { get; set; } = string.Empty;
    public string UserId { get; set; } = string.Empty;
    public int? ChildProfileId { get; set; }
    public string ChildFirstName { get; set; } = string.Empty;
    public int? Age { get; set; }
    public string FormattedContext { get; set; } = string.Empty;
    public string EmotionalMemoryContext { get; set; } = string.Empty;
    public List<AIMemoryItemDto> Memories { get; set; } = new();
    public List<string> ActiveActivities { get; set; } = new();
    public VoiceActivityFeedbackDto? ActivityFeedback { get; set; }
    public List<VoiceLinkedChildDto> LinkedChildren { get; set; } = new();
    public List<ChatMessageDto> RecentConversation { get; set; } = new();
}

public class VoiceEmotionObservationRequest
{
    [Required, StringLength(64), RegularExpression(@"^[A-Za-z0-9._:-]+$")]
    public string SessionId { get; set; } = string.Empty;

    [Required, StringLength(64), RegularExpression(@"^[A-Za-z0-9._:-]+$")]
    public string SourceTurnId { get; set; } = string.Empty;

    [Required, StringLength(24)]
    public string Origin { get; set; } = string.Empty;

    [Required, StringLength(40)]
    public string State { get; set; } = string.Empty;

    [Required, StringLength(16)]
    public string EvidenceStrength { get; set; } = string.Empty;

    [Required, StringLength(16)]
    public string EvidenceQuality { get; set; } = string.Empty;

    [Required, StringLength(16)]
    public string AnalysisQuality { get; set; } = string.Empty;

    [Required, StringLength(16)]
    public string Uncertainty { get; set; } = string.Empty;
}

public class VoiceEmotionCorrectionRequest
{
    [Required, StringLength(64)]
    public string SessionId { get; set; } = string.Empty;

    [Required, StringLength(64), RegularExpression(@"^[A-Za-z0-9._:-]+$")]
    public string SourceTurnId { get; set; } = string.Empty;
}

public class VoiceMessageRequest
{
    [Required, StringLength(64)]
    public string SessionId { get; set; } = string.Empty;

    [StringLength(64)]
    public string? ClientMessageId { get; set; }

    [Required]
    public string Sender { get; set; } = "user"; // "user" or "assistant"

    [Required, StringLength(2000)]
    public string Message { get; set; } = string.Empty;

    [StringLength(20)]
    public string? Language { get; set; }

    [StringLength(40)]
    public string? SafetyTier { get; set; }
}

public class VoiceMessageResponse
{
    public int MessageId { get; set; }
    public string SessionId { get; set; } = string.Empty;
    public string Sender { get; set; } = string.Empty;
    public string SafetyClassification { get; set; } = "Ordinary";
    public DateTime CreatedAt { get; set; }
}

public class VoiceEventRequest
{
    [Required, StringLength(64)]
    public string SessionId { get; set; } = string.Empty;

    [Required, StringLength(50)]
    public string EventType { get; set; } = string.Empty;

    [StringLength(500)]
    public string? Metadata { get; set; }
}

public class VoiceSessionEndRequest
{
    [Required, StringLength(64)]
    public string SessionId { get; set; } = string.Empty;

    [Required]
    public string Status { get; set; } = VoiceSessionStatuses.Completed;

    [Range(0, 86400)]
    public int? DurationSeconds { get; set; }

    [StringLength(500)]
    public string? Metadata { get; set; }
}

public class VoiceMemoryCandidateRequest
{
    [Required, StringLength(64)]
    public string SessionId { get; set; } = string.Empty;

    [Required, StringLength(50)]
    public string Category { get; set; } = AIMemoryCategories.Interest;

    [Required, StringLength(100)]
    public string Key { get; set; } = string.Empty;

    [Required, StringLength(500)]
    public string Value { get; set; } = string.Empty;

    public string Confidence { get; set; } = AIMemoryConfidence.Inferred;
}
