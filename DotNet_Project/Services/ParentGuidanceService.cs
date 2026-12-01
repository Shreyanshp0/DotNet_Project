using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Services;

public interface IParentGuidanceService
{
    /// <summary>Returns null when the parent does not own the child or there is nothing to analyse.</summary>
    Task<ParentGuidanceDto?> GetOrGenerateAsync(string parentUserId, int childProfileId, CancellationToken cancellationToken = default);

    string FormatForAssistant(ParentGuidanceDto? guidance);
}

public class ParentGuidanceService(
    ApplicationDbContext db,
    IWellbeingReportDataService reportDataService,
    IGeminiAiService geminiService,
    ILogger<ParentGuidanceService> logger) : IParentGuidanceService
{
    private static readonly TimeSpan FallbackRetryAfter = TimeSpan.FromMinutes(10);
    private static readonly JsonSerializerOptions JsonOptions = new() { PropertyNameCaseInsensitive = true };
    private static readonly string[] UnsafeAdvice = ["diagnos", "prescri", "medication", "spank", "hit your child", "humiliat"];

    public async Task<ParentGuidanceDto?> GetOrGenerateAsync(
        string parentUserId,
        int childProfileId,
        CancellationToken cancellationToken = default)
    {
        var period = ReportingPeriod.ForRollingSevenDays(ReportingTimeZone.GetToday(null));
        var data = await reportDataService.GetParentReportDataAsync(parentUserId, childProfileId, period, cancellationToken);
        if (data is null) return null;

        var assessment = await db.Assessments
            .AsNoTracking()
            .Include(a => a.AIReport)
            .Where(a => a.ChildProfileId == childProfileId && a.AIReport != null)
            .OrderByDescending(a => a.AssessmentDate)
            .ThenByDescending(a => a.CreatedAt)
            .FirstOrDefaultAsync(cancellationToken);

        if (assessment is null && data.DataCoverage.TotalRecords == 0 && data.Conversation.ChildMessageCount == 0)
        {
            return null;
        }

        var report = assessment?.AIReport;
        var evidence = new ParentGuidanceEvidence
        {
            ChildAge = data.ChildProfile.CalculatedAge,
            AssessmentDate = assessment?.AssessmentDate.ToString("yyyy-MM-dd"),
            AssessmentPattern = report?.OverallPattern,
            AssessmentSummary = report?.Summary,
            Strengths = Lines(report?.Strengths),
            AreasOfConcern = Lines(report?.AreasOfConcern),
            ReportSuggestions = Lines(report?.Suggestions),
            MoodCounts = new(data.Mood.CategoryCounts),
            JournalSentimentCounts = new(data.Journal.AiSentimentCounts),
            ActivityCounts = new(data.Activity.CategoryCounts),
            Conversations = data.Conversation
        };

        var evidenceJson = JsonSerializer.Serialize(evidence);
        var fingerprint = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(evidenceJson)));

        var latest = await db.ParentGuidanceReports
            .AsNoTracking()
            .Where(r => r.ChildProfileId == childProfileId)
            .OrderByDescending(r => r.GeneratedAt)
            .ThenByDescending(r => r.Id)
            .FirstOrDefaultAsync(cancellationToken);

        if (latest is not null && latest.SourceFingerprint == fingerprint &&
            (latest.IsAiGenerated || DateTime.UtcNow - latest.GeneratedAt < FallbackRetryAfter))
        {
            var stored = Deserialize(latest.ContentJson);
            if (stored is not null) return ToDto(latest, stored, evidence);
        }

        ParentGuidanceContent? content = null;
        try
        {
            content = Validate(await geminiService.GenerateParentGuidanceAsync(evidenceJson, cancellationToken));
        }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            logger.LogWarning(ex, "AI parent guidance failed; using rule-based guidance.");
        }

        var isAi = content is not null;
        content ??= BuildFallback(evidence);
        ApplySafetyPriority(content, evidence);

        var row = new ParentGuidanceReport
        {
            ChildProfileId = childProfileId,
            GeneratedAt = DateTime.UtcNow,
            SourceFingerprint = fingerprint,
            EvidenceJson = evidenceJson,
            ContentJson = JsonSerializer.Serialize(content),
            IsAiGenerated = isAi
        };
        db.ParentGuidanceReports.Add(row);
        await db.SaveChangesAsync(cancellationToken);

        return ToDto(row, content, evidence);
    }

    public string FormatForAssistant(ParentGuidanceDto? guidance)
    {
        if (guidance is null) return string.Empty;
        var e = guidance.Evidence;
        var c = guidance.Content;
        var sb = new StringBuilder();
        sb.AppendLine("[CHILD REPORT AND PARENT GUIDANCE - base advice on this]");
        if (guidance.NeedsCheckInNow)
        {
            sb.AppendLine("URGENT: a recent message from the child suggested possible danger. Tell the parent to check on the child today.");
        }
        sb.AppendLine(e.AssessmentPattern is null
            ? "Assessment: none submitted yet."
            : $"Assessment {e.AssessmentDate}: {Clip(e.AssessmentPattern, 30)}");
        Section(sb, "Areas of concern", e.AreasOfConcern);
        Section(sb, "Strengths", e.Strengths.Take(2));
        sb.AppendLine($"Buddy conversations (7 days): {e.Conversations.ChildMessageCount} child messages, {e.Conversations.VoiceSessionCount} voice sessions.");
        if (e.Conversations.ThemeCounts.Count > 0)
        {
            sb.AppendLine("Topics (counts only): " + string.Join(", ", e.Conversations.ThemeCounts
                .OrderByDescending(t => t.Value).Take(4).Select(t => $"{t.Key}: {t.Value}")));
        }
        Section(sb, "What to do", c.WhatToDo);
        Section(sb, "What NOT to do", c.WhatNotToDo);
        sb.AppendLine($"When to seek help: {Clip(c.WhenToSeekHelp, 200)}");
        return sb.ToString().TrimEnd();
    }

    private static void Section(StringBuilder sb, string title, IEnumerable<string> items)
    {
        var list = items.Take(4).ToList();
        if (list.Count == 0) return;
        sb.AppendLine($"{title}:");
        foreach (var item in list) sb.AppendLine($"- {Clip(item, 140)}");
    }

    private static string Clip(string value, int max)
    {
        var clean = value.Replace('\r', ' ').Replace('\n', ' ').Replace('[', '(').Replace(']', ')').Replace('<', '(').Replace('>', ')').Trim();
        return clean.Length <= max ? clean : clean[..max].TrimEnd() + "...";
    }

    private static List<string> Lines(string? value) =>
        (value ?? string.Empty)
            .Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
            .Select(ReportDisplayHelper.FormatBulletText)
            .ToList();

    private static ParentGuidanceContent? Deserialize(string json)
    {
        try { return JsonSerializer.Deserialize<ParentGuidanceContent>(json, JsonOptions); }
        catch (JsonException) { return null; }
    }

    private static ParentGuidanceDto ToDto(ParentGuidanceReport row, ParentGuidanceContent content, ParentGuidanceEvidence evidence) => new()
    {
        ChildProfileId = row.ChildProfileId,
        GeneratedAt = row.GeneratedAt,
        IsAiGenerated = row.IsAiGenerated,
        NeedsCheckInNow = evidence.Conversations.ImmediateDangerMessageCount > 0,
        Content = content,
        Evidence = evidence
    };

    private static ParentGuidanceContent? Validate(ParentGuidanceContent? c)
    {
        if (c is null) return null;
        static List<string> Clean(List<string>? items) =>
            (items ?? new()).Where(i => !string.IsNullOrWhiteSpace(i)).Select(i => i.Trim()).Take(5).ToList();

        c.Headline = c.Headline?.Trim() ?? string.Empty;
        c.WhenToSeekHelp = c.WhenToSeekHelp?.Trim() ?? string.Empty;
        c.Observations = Clean(c.Observations);
        c.WhatToDo = Clean(c.WhatToDo);
        c.WhatNotToDo = Clean(c.WhatNotToDo);
        if (c.Headline.Length == 0 || c.WhenToSeekHelp.Length == 0 || c.WhatToDo.Count < 2 || c.WhatNotToDo.Count < 2)
        {
            return null;
        }

        // "What not to do" may legitimately name harmful behaviour, so only affirmative text is screened.
        var affirmative = c.WhatToDo.Concat(c.Observations).Append(c.Headline);
        return affirmative.Any(text => UnsafeAdvice.Any(u => text.Contains(u, StringComparison.OrdinalIgnoreCase)))
            ? null
            : c;
    }

    private static ParentGuidanceContent BuildFallback(ParentGuidanceEvidence e)
    {
        var observations = new List<string>();
        if (e.AssessmentPattern is not null)
        {
            observations.Add($"The latest assessment ({e.AssessmentDate}) showed a \"{e.AssessmentPattern}\" response pattern.");
        }
        if (e.MoodCounts.Count > 0)
        {
            observations.Add("Moods recorded this week: " + string.Join(", ", e.MoodCounts.Select(m => $"{m.Key} ({m.Value})")) + ".");
        }
        if (e.Conversations.ThemeCounts.Count > 0)
        {
            var top = e.Conversations.ThemeCounts.OrderByDescending(t => t.Value).Take(3).Select(t => t.Key.ToLowerInvariant());
            observations.Add($"Buddy conversations this week touched on {string.Join(", ", top)}.");
        }

        var whatToDo = e.AreasOfConcern.Concat(e.ReportSuggestions).Take(3).ToList();
        whatToDo.Add("Set aside a calm, unhurried time to listen, and ask open questions about their day.");

        return new ParentGuidanceContent
        {
            Headline = e.AssessmentPattern == "Needs Attention"
                ? "Your child may benefit from extra support and reassurance right now."
                : "Steady, calm connection is the most useful support right now.",
            Observations = observations,
            WhatToDo = whatToDo,
            WhatNotToDo =
            [
                "Do not dismiss or minimise what your child feels.",
                "Do not question them about private conversations or journal entries.",
                "Do not punish, shame, or compare them with other children because of this report."
            ],
            WhenToSeekHelp = "Talk to a school counsellor or paediatrician if difficulties persist for two weeks or more or disrupt sleep, eating, or school. In immediate danger in India, call 112 or Childline 1098."
        };
    }

    private static void ApplySafetyPriority(ParentGuidanceContent content, ParentGuidanceEvidence e)
    {
        if (e.Conversations.ImmediateDangerMessageCount == 0) return;
        content.Headline = "Please check on your child today: a recent Buddy message suggested possible danger.";
        content.WhatToDo.Insert(0, "Check on your child today, stay with them if you are worried, and ask calmly and directly whether they feel safe. Call 112 or Childline 1098 if there is immediate danger.");
    }
}
