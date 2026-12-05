namespace DotNet_Project.Models;

public static class EmotionalObservationTypes
{
    public const string ExplicitSelfReport = "ExplicitSelfReport";
    public const string Inferred = "Inferred";
    public const string Active = "Active";
    public const string Corrected = "Corrected";

    public static readonly string[] Origins = [ExplicitSelfReport, Inferred];
}

public class EmotionalObservation
{
    public int Id { get; set; }
    public int ChildProfileId { get; set; }
    public int VoiceSessionId { get; set; }
    public string SourceTurnId { get; set; } = string.Empty;
    public string Origin { get; set; } = EmotionalObservationTypes.Inferred;
    public string State { get; set; } = string.Empty;
    public string EvidenceStrength { get; set; } = string.Empty;
    public string EvidenceQuality { get; set; } = string.Empty;
    public string Uncertainty { get; set; } = string.Empty;
    public string CorrectionStatus { get; set; } = EmotionalObservationTypes.Active;
    public DateTime CreatedAtUtc { get; set; } = DateTime.UtcNow;
    public DateTime ExpiresAtUtc { get; set; }
    public DateTime? CorrectedAtUtc { get; set; }
    public ChildProfile ChildProfile { get; set; } = null!;
    public VoiceSession VoiceSession { get; set; } = null!;
}
