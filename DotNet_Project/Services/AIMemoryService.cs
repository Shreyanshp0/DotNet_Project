using System.Text.RegularExpressions;
using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Services;

public interface IAIMemoryService
{
    Task<List<AIMemoryItem>> GetChildMemoriesAsync(int childProfileId, CancellationToken cancellationToken = default);
    Task<List<AIMemoryItem>> GetParentMemoriesAsync(string parentUserId, CancellationToken cancellationToken = default);
    Task<AIMemoryItem?> UpsertChildMemoryAsync(int childProfileId, UpsertMemoryRequest request, string sourceType = "UserStated", string? conversationId = null, CancellationToken cancellationToken = default);
    Task<AIMemoryItem?> UpsertParentMemoryAsync(string parentUserId, UpsertMemoryRequest request, string sourceType = "UserStated", string? conversationId = null, CancellationToken cancellationToken = default);
    Task<AIMemoryItem?> UpdateChildMemoryAsync(int childProfileId, int memoryId, string newValue, CancellationToken cancellationToken = default);
    Task<bool> DeleteChildMemoryAsync(int childProfileId, int memoryId, CancellationToken cancellationToken = default);
    Task<AIMemoryItem?> UpdateParentMemoryAsync(string parentUserId, int memoryId, string newValue, CancellationToken cancellationToken = default);
    Task<bool> DeleteParentMemoryAsync(string parentUserId, int memoryId, CancellationToken cancellationToken = default);
    Task ExtractAndStoreFromChildTurnAsync(int childProfileId, string conversationId, string userMessage, List<ChatMessage> history, CancellationToken cancellationToken = default);
    Task ExtractAndStoreFromParentTurnAsync(string parentUserId, string conversationId, string userMessage, List<ParentChatMessage> history, CancellationToken cancellationToken = default);
    bool IsSafeMemoryCandidate(string? value);
}

public class AIMemoryService(ApplicationDbContext db) : IAIMemoryService
{
    private static readonly string[] ProhibitedMemoryTerms =
    [
        "diagnos", "disorder", "medication", "prescrib", "therapy", "password",
        "journal", "secret", "suicide", "self-harm", "hurt myself", "kill"
    ];

    private static readonly Regex EmailOrPhoneRegex = new(
        @"([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})|(\+?\d[\d\s-]{7,}\d)",
        RegexOptions.Compiled);

    public async Task<List<AIMemoryItem>> GetChildMemoriesAsync(int childProfileId, CancellationToken cancellationToken = default)
    {
        var now = DateTime.UtcNow;
        return await db.AIMemoryItems
            .AsNoTracking()
            .Where(m => m.OwnerType == "Child" &&
                        m.ChildProfileId == childProfileId &&
                        (m.ExpiresAt == null || m.ExpiresAt > now))
            .OrderByDescending(m => m.Confidence == AIMemoryConfidence.Confirmed)
            .ThenByDescending(m => m.RelevanceScore)
            .ThenByDescending(m => m.UpdatedAt)
            .Take(12)
            .ToListAsync(cancellationToken);
    }

    public async Task<List<AIMemoryItem>> GetParentMemoriesAsync(string parentUserId, CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(parentUserId)) return new List<AIMemoryItem>();
        var now = DateTime.UtcNow;
        return await db.AIMemoryItems
            .AsNoTracking()
            .Where(m => m.OwnerType == "Parent" &&
                        m.ParentUserId == parentUserId &&
                        (m.ExpiresAt == null || m.ExpiresAt > now))
            .OrderByDescending(m => m.Confidence == AIMemoryConfidence.Confirmed)
            .ThenByDescending(m => m.RelevanceScore)
            .ThenByDescending(m => m.UpdatedAt)
            .Take(12)
            .ToListAsync(cancellationToken);
    }

    public async Task<AIMemoryItem?> UpsertChildMemoryAsync(
        int childProfileId,
        UpsertMemoryRequest request,
        string sourceType = "UserStated",
        string? conversationId = null,
        CancellationToken cancellationToken = default)
    {
        if (!AIMemoryCategories.All.Contains(request.Category) || !IsSafeMemoryCandidate(request.Value))
        {
            return null;
        }

        var key = NormalizeKey(request.Key);
        if (string.IsNullOrWhiteSpace(key)) return null;

        var confidence = request.Confidence == AIMemoryConfidence.Confirmed
            ? AIMemoryConfidence.Confirmed
            : AIMemoryConfidence.Inferred;

        var existing = await db.AIMemoryItems
            .FirstOrDefaultAsync(m => m.OwnerType == "Child" &&
                                      m.ChildProfileId == childProfileId &&
                                      m.Category == request.Category &&
                                      m.Key == key, cancellationToken);

        var now = DateTime.UtcNow;
        var cleanValue = SanitizeValue(request.Value);

        if (existing is not null)
        {
            existing.Value = cleanValue;
            existing.SourceType = sourceType;
            existing.Confidence = confidence;
            existing.SourceConversationId = conversationId;
            existing.ExpiresAt = request.ExpiresAt;
            existing.UpdatedAt = now;
        }
        else
        {
            existing = new AIMemoryItem
            {
                OwnerType = "Child",
                ChildProfileId = childProfileId,
                ParentUserId = null,
                Category = request.Category,
                Key = key,
                Value = cleanValue,
                SourceType = sourceType,
                Confidence = confidence,
                SourceConversationId = conversationId,
                ExpiresAt = request.ExpiresAt,
                CreatedAt = now,
                UpdatedAt = now
            };
            db.AIMemoryItems.Add(existing);
        }

        await db.SaveChangesAsync(cancellationToken);
        return existing;
    }

    public async Task<AIMemoryItem?> UpsertParentMemoryAsync(
        string parentUserId,
        UpsertMemoryRequest request,
        string sourceType = "UserStated",
        string? conversationId = null,
        CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(parentUserId) ||
            !AIMemoryCategories.All.Contains(request.Category) ||
            !IsSafeMemoryCandidate(request.Value))
        {
            return null;
        }

        var key = NormalizeKey(request.Key);
        if (string.IsNullOrWhiteSpace(key)) return null;

        var confidence = request.Confidence == AIMemoryConfidence.Confirmed
            ? AIMemoryConfidence.Confirmed
            : AIMemoryConfidence.Inferred;

        var existing = await db.AIMemoryItems
            .FirstOrDefaultAsync(m => m.OwnerType == "Parent" &&
                                      m.ParentUserId == parentUserId &&
                                      m.Category == request.Category &&
                                      m.Key == key, cancellationToken);

        var now = DateTime.UtcNow;
        var cleanValue = SanitizeValue(request.Value);

        if (existing is not null)
        {
            existing.Value = cleanValue;
            existing.SourceType = sourceType;
            existing.Confidence = confidence;
            existing.SourceConversationId = conversationId;
            existing.ExpiresAt = request.ExpiresAt;
            existing.UpdatedAt = now;
        }
        else
        {
            existing = new AIMemoryItem
            {
                OwnerType = "Parent",
                ChildProfileId = null,
                ParentUserId = parentUserId,
                Category = request.Category,
                Key = key,
                Value = cleanValue,
                SourceType = sourceType,
                Confidence = confidence,
                SourceConversationId = conversationId,
                ExpiresAt = request.ExpiresAt,
                CreatedAt = now,
                UpdatedAt = now
            };
            db.AIMemoryItems.Add(existing);
        }

        await db.SaveChangesAsync(cancellationToken);
        return existing;
    }

    public async Task<AIMemoryItem?> UpdateChildMemoryAsync(int childProfileId, int memoryId, string newValue, CancellationToken cancellationToken = default)
    {
        if (!IsSafeMemoryCandidate(newValue)) return null;

        var item = await db.AIMemoryItems
            .FirstOrDefaultAsync(m => m.Id == memoryId && m.OwnerType == "Child" && m.ChildProfileId == childProfileId, cancellationToken);
        if (item is null) return null;

        item.Value = SanitizeValue(newValue);
        item.Confidence = AIMemoryConfidence.Confirmed;
        item.UpdatedAt = DateTime.UtcNow;
        await db.SaveChangesAsync(cancellationToken);
        return item;
    }

    public async Task<bool> DeleteChildMemoryAsync(int childProfileId, int memoryId, CancellationToken cancellationToken = default)
    {
        var item = await db.AIMemoryItems
            .FirstOrDefaultAsync(m => m.Id == memoryId && m.OwnerType == "Child" && m.ChildProfileId == childProfileId, cancellationToken);
        if (item is null) return false;

        db.AIMemoryItems.Remove(item);
        await db.SaveChangesAsync(cancellationToken);
        return true;
    }

    public async Task<AIMemoryItem?> UpdateParentMemoryAsync(string parentUserId, int memoryId, string newValue, CancellationToken cancellationToken = default)
    {
        if (!IsSafeMemoryCandidate(newValue)) return null;

        var item = await db.AIMemoryItems
            .FirstOrDefaultAsync(m => m.Id == memoryId && m.OwnerType == "Parent" && m.ParentUserId == parentUserId, cancellationToken);
        if (item is null) return null;

        item.Value = SanitizeValue(newValue);
        item.Confidence = AIMemoryConfidence.Confirmed;
        item.UpdatedAt = DateTime.UtcNow;
        await db.SaveChangesAsync(cancellationToken);
        return item;
    }

    public async Task<bool> DeleteParentMemoryAsync(string parentUserId, int memoryId, CancellationToken cancellationToken = default)
    {
        var item = await db.AIMemoryItems
            .FirstOrDefaultAsync(m => m.Id == memoryId && m.OwnerType == "Parent" && m.ParentUserId == parentUserId, cancellationToken);
        if (item is null) return false;

        db.AIMemoryItems.Remove(item);
        await db.SaveChangesAsync(cancellationToken);
        return true;
    }

    public async Task ExtractAndStoreFromChildTurnAsync(
        int childProfileId,
        string conversationId,
        string userMessage,
        List<ChatMessage> history,
        CancellationToken cancellationToken = default)
    {
        if (ContainsDoNotRememberDirective(userMessage) || !IsSafeMemoryCandidate(userMessage)) return;

        foreach (var candidate in ExtractPreferencesFromText(userMessage))
        {
            await UpsertChildMemoryAsync(childProfileId, candidate, "UserStated", conversationId, cancellationToken);
        }

        if (history.Count >= 5)
        {
            var topics = history
                .Where(m => m.Sender == "child" && IsSafeMemoryCandidate(m.Message))
                .Select(m => ShortSnippet(m.Message, 55))
                .Append(ShortSnippet(userMessage, 55))
                .TakeLast(3)
                .ToList();

            if (topics.Count > 0)
            {
                var summaryText = $"Topics discussed: {string.Join("; ", topics)}";
                await UpsertChildMemoryAsync(childProfileId, new UpsertMemoryRequest
                {
                    Category = AIMemoryCategories.ConversationSummary,
                    Key = $"conv_{NormalizeKey(conversationId)}",
                    Value = summaryText,
                    Confidence = AIMemoryConfidence.Inferred,
                    ExpiresAt = DateTime.UtcNow.AddDays(30)
                }, "ConversationSummary", conversationId, cancellationToken);
            }
        }
    }

    public async Task ExtractAndStoreFromParentTurnAsync(
        string parentUserId,
        string conversationId,
        string userMessage,
        List<ParentChatMessage> history,
        CancellationToken cancellationToken = default)
    {
        if (ContainsDoNotRememberDirective(userMessage) || !IsSafeMemoryCandidate(userMessage)) return;

        foreach (var candidate in ExtractPreferencesFromText(userMessage))
        {
            await UpsertParentMemoryAsync(parentUserId, candidate, "UserStated", conversationId, cancellationToken);
        }

        if (history.Count >= 5)
        {
            var topics = history
                .Where(m => m.Sender == "parent" && IsSafeMemoryCandidate(m.Message))
                .Select(m => ShortSnippet(m.Message, 55))
                .Append(ShortSnippet(userMessage, 55))
                .TakeLast(3)
                .ToList();

            if (topics.Count > 0)
            {
                var summaryText = $"Topics discussed: {string.Join("; ", topics)}";
                await UpsertParentMemoryAsync(parentUserId, new UpsertMemoryRequest
                {
                    Category = AIMemoryCategories.ConversationSummary,
                    Key = $"conv_{NormalizeKey(conversationId)}",
                    Value = summaryText,
                    Confidence = AIMemoryConfidence.Inferred,
                    ExpiresAt = DateTime.UtcNow.AddDays(30)
                }, "ConversationSummary", conversationId, cancellationToken);
            }
        }
    }

    private static bool ContainsDoNotRememberDirective(string? value)
    {
        if (string.IsNullOrWhiteSpace(value)) return false;
        var lower = value.ToLowerInvariant();
        return lower.Contains("don't remember") ||
               lower.Contains("do not remember") ||
               lower.Contains("forget that") ||
               lower.Contains("forget this") ||
               lower.Contains("do not store");
    }

    public bool IsSafeMemoryCandidate(string? value)
    {
        if (string.IsNullOrWhiteSpace(value)) return false;
        if (BuddySafetyEvaluator.Classify(value) != BuddySafetyTier.Ordinary) return false;
        if (EmailOrPhoneRegex.IsMatch(value)) return false;

        var lower = value.ToLowerInvariant();
        return !ProhibitedMemoryTerms.Any(term => lower.Contains(term));
    }

    private static List<UpsertMemoryRequest> ExtractPreferencesFromText(string message)
    {
        var results = new List<UpsertMemoryRequest>();
        var lower = message.ToLowerInvariant();

        var hobbyMatch = Regex.Match(message, @"(?:i like|i love|my favorite (?:hobby|activity|thing) is)\s+([a-zA-Z0-9 ,'-]{2,60})", RegexOptions.IgnoreCase);
        if (hobbyMatch.Success)
        {
            results.Add(new UpsertMemoryRequest
            {
                Category = AIMemoryCategories.Interest,
                Key = "stated_interest",
                Value = hobbyMatch.Groups[1].Value.Trim().TrimEnd('.', '!'),
                Confidence = AIMemoryConfidence.Inferred,
                ExpiresAt = DateTime.UtcNow.AddDays(60)
            });
        }

        var goalMatch = Regex.Match(message, @"(?:my goal is|i want to try|i want to work on)\s+([a-zA-Z0-9 ,'-]{3,80})", RegexOptions.IgnoreCase);
        if (goalMatch.Success)
        {
            results.Add(new UpsertMemoryRequest
            {
                Category = AIMemoryCategories.Goal,
                Key = "stated_goal",
                Value = goalMatch.Groups[1].Value.Trim().TrimEnd('.', '!'),
                Confidence = AIMemoryConfidence.Inferred,
                ExpiresAt = DateTime.UtcNow.AddDays(30)
            });
        }

        if (lower.Contains("keep it short") || lower.Contains("short replies"))
        {
            results.Add(new UpsertMemoryRequest
            {
                Category = AIMemoryCategories.CommunicationPreference,
                Key = "reply_length",
                Value = "Prefers short, simple replies",
                Confidence = AIMemoryConfidence.Inferred,
                ExpiresAt = DateTime.UtcNow.AddDays(90)
            });
        }

        if (lower.Contains("breathing helps") || lower.Contains("prefer breathing"))
        {
            results.Add(new UpsertMemoryRequest
            {
                Category = AIMemoryCategories.ActivityPreference,
                Key = "preferred_activity",
                Value = "Breathing exercises",
                Confidence = AIMemoryConfidence.Inferred,
                ExpiresAt = DateTime.UtcNow.AddDays(90)
            });
        }

        if (Regex.IsMatch(message,
                @"\b(?:i prefer (?:you to )?(?:listen|listening)|i just want you to listen|(?:please\s+)?just listen|i only want to talk|please listen before (?:giving|offering) advice|i don't want advice|i do not want advice|i'd rather just talk)\b",
                RegexOptions.IgnoreCase))
        {
            results.Add(new UpsertMemoryRequest
            {
                Category = AIMemoryCategories.CommunicationPreference,
                Key = "support_style",
                Value = "Prefers listening before suggestions",
                Confidence = AIMemoryConfidence.Inferred,
                ExpiresAt = DateTime.UtcNow.AddDays(90)
            });
        }

        if (Regex.IsMatch(message,
                @"\b(?:i don't like|i do not like|please don't suggest|please do not suggest)\s+(?:doing\s+)?breathing(?:\s+exercises?)?\b",
                RegexOptions.IgnoreCase))
        {
            results.Add(new UpsertMemoryRequest
            {
                Category = AIMemoryCategories.ActivityPreference,
                Key = "declined_activity_breathing",
                Value = "Does not want breathing exercises suggested",
                Confidence = AIMemoryConfidence.Inferred,
                ExpiresAt = DateTime.UtcNow.AddDays(90)
            });
        }

        if (lower.Contains("speak in hindi") || lower.Contains("talk in hindi"))
        {
            results.Add(new UpsertMemoryRequest
            {
                Category = AIMemoryCategories.CommunicationPreference,
                Key = "language_preference",
                Value = "Hindi",
                Confidence = AIMemoryConfidence.Inferred,
                ExpiresAt = DateTime.UtcNow.AddDays(90)
            });
        }
        else if (lower.Contains("hinglish"))
        {
            results.Add(new UpsertMemoryRequest
            {
                Category = AIMemoryCategories.CommunicationPreference,
                Key = "language_preference",
                Value = "Hinglish",
                Confidence = AIMemoryConfidence.Inferred,
                ExpiresAt = DateTime.UtcNow.AddDays(90)
            });
        }

        return results;
    }

    private static string NormalizeKey(string key)
    {
        var cleaned = Regex.Replace(key.Trim().ToLowerInvariant(), @"[^a-z0-9_-]", "_");
        return cleaned.Length <= 100 ? cleaned : cleaned[..100];
    }

    private static string SanitizeValue(string value)
    {
        var cleaned = value.Replace("\r", " ").Replace("\n", " ").Trim();
        return cleaned.Length <= 500 ? cleaned : cleaned[..497] + "...";
    }

    private static string ShortSnippet(string text, int maxLen)
    {
        var cleaned = text.Replace("\r", " ").Replace("\n", " ").Trim();
        return cleaned.Length <= maxLen ? cleaned : cleaned[..(maxLen - 3)] + "...";
    }
}
