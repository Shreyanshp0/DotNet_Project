namespace DotNet_Project.Models;

public class VoiceSession
{
    public int Id { get; set; }
    public string SessionId { get; set; } = string.Empty;
    public string UserId { get; set; } = string.Empty;
    public int? ChildProfileId { get; set; }
    public string VoiceMode { get; set; } = string.Empty; // ChildBuddy or ParentBuddy
    public string PreferredLanguage { get; set; } = "English"; // English, Hindi, Hinglish
    public string ConversationId { get; set; } = string.Empty;
    public string LiveKitRoomName { get; set; } = string.Empty;
    public string Status { get; set; } = "Active"; // Active, Completed, Interrupted, Failed, Expired
    public DateTime StartedAt { get; set; } = DateTime.UtcNow;
    public DateTime? EndedAt { get; set; }
    public int? DurationSeconds { get; set; }
    public int TurnCount { get; set; }
    public string? MetadataJson { get; set; }
    public DateTime CreatedAt { get; set; } = DateTime.UtcNow;

    public ApplicationUser User { get; set; } = null!;
    public ChildProfile? ChildProfile { get; set; }
    public List<VoiceSessionEvent> Events { get; set; } = new();
    public ICollection<EmotionalObservation> EmotionalObservations { get; set; } = new List<EmotionalObservation>();
}

public class VoiceSessionEvent
{
    public int Id { get; set; }
    public int VoiceSessionId { get; set; }
    public string EventType { get; set; } = string.Empty;
    public string? Metadata { get; set; }
    public DateTime OccurredAt { get; set; } = DateTime.UtcNow;

    public VoiceSession VoiceSession { get; set; } = null!;
}
