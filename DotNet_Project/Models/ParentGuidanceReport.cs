namespace DotNet_Project.Models;

/// <summary>History of parent guidance. A new row is stored when the underlying evidence changes.</summary>
public class ParentGuidanceReport
{
    public int Id { get; set; }
    public int ChildProfileId { get; set; }
    public DateTime GeneratedAt { get; set; } = DateTime.UtcNow;
    public string SourceFingerprint { get; set; } = string.Empty;
    public string EvidenceJson { get; set; } = string.Empty;
    public string ContentJson { get; set; } = string.Empty;
    public bool IsAiGenerated { get; set; }
    public ChildProfile ChildProfile { get; set; } = null!;
}
