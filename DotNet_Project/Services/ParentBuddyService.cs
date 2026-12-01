using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Logging;

namespace DotNet_Project.Services;

public interface IParentBuddyService
{
    Task<ChatSendMessageResponse> SendMessageAsync(string parentUserId, string message, string? conversationId, int? childProfileId = null);
    Task<ChatHistoryResponse> GetHistoryAsync(string parentUserId, string conversationId);
    Task<List<ChatConversationSummaryDto>> GetConversationsAsync(string parentUserId);
}

public class ParentBuddyService(
    ApplicationDbContext db,
    IGeminiAiService geminiService,
    IAIContextService? aiContextService = null,
    IAIContextFormatter? contextFormatter = null,
    ILogger<ParentBuddyService>? logger = null,
    IAIMemoryService? aiMemoryService = null,
    IActionPlanService? actionPlanService = null,
    IParentGuidanceService? guidanceService = null) : IParentBuddyService
{
    public async Task<ChatSendMessageResponse> SendMessageAsync(string parentUserId, string message, string? conversationId, int? childProfileId = null)
    {
        var parentUser = await db.Users.FirstOrDefaultAsync(u => u.Id == parentUserId)
            ?? throw new KeyNotFoundException("Parent user not found.");

        if (childProfileId.HasValue)
        {
            var ownsChild = await db.ChildProfiles
                .AsNoTracking()
                .AnyAsync(c => c.Id == childProfileId.Value && c.ParentUserId == parentUserId);
            if (!ownsChild)
            {
                throw new UnauthorizedAccessException("Child profile not found or not owned by parent.");
            }
        }

        var activeConvId = string.IsNullOrWhiteSpace(conversationId)
            ? $"pconv-{Guid.NewGuid():N}"
            : conversationId.Trim();

        var parentMsg = new ParentChatMessage
        {
            ParentUserId = parentUserId,
            ConversationId = activeConvId,
            Sender = "parent",
            Message = message.Trim(),
            CreatedAt = DateTime.UtcNow
        };
        db.ParentChatMessages.Add(parentMsg);
        await db.SaveChangesAsync();

        var recentHistory = await db.ParentChatMessages
            .Where(m => m.ParentUserId == parentUserId && m.ConversationId == activeConvId && m.Id != parentMsg.Id)
            .OrderByDescending(m => m.CreatedAt)
            .Take(6)
            .ToListAsync();
        recentHistory.Reverse();

        string? formattedContext = null;
        if (contextFormatter is not null)
        {
            try
            {
                if (childProfileId.HasValue && aiContextService is not null)
                {
                    var parentContext = await aiContextService.BuildParentContextAsync(parentUserId, childProfileId.Value);
                    formattedContext = contextFormatter.FormatParentContext(parentContext);
                }

                var parentMemories = aiMemoryService is not null
                    ? await aiMemoryService.GetParentMemoriesAsync(parentUserId)
                    : new List<AIMemoryItem>();
                var childFeedback = childProfileId.HasValue && actionPlanService is not null
                    ? await actionPlanService.GetChildFeedbackSummaryAsync(childProfileId.Value)
                    : null;
                var memBlock = contextFormatter.FormatMemoryAndFeedback(parentMemories, childFeedback);
                if (!string.IsNullOrWhiteSpace(memBlock))
                {
                    formattedContext = string.IsNullOrWhiteSpace(formattedContext)
                        ? memBlock
                        : $"{formattedContext}\n\n{memBlock}";
                }
            }
            catch (Exception ex)
            {
                logger?.LogWarning(ex, "Failed to build parent AI context. Proceeding without context.");
            }
        }

        if (childProfileId.HasValue && guidanceService is not null)
        {
            try
            {
                var guidance = guidanceService.FormatForAssistant(
                    await guidanceService.GetOrGenerateAsync(parentUserId, childProfileId.Value));
                if (!string.IsNullOrWhiteSpace(guidance))
                {
                    formattedContext = $"{guidance}\n\n{formattedContext}".TrimEnd();
                }
            }
            catch (Exception ex)
            {
                logger?.LogWarning(ex, "Failed to build parent guidance. Proceeding without it.");
            }
        }

        var replyText = await geminiService.GenerateParentBuddyReplyAsync(parentUser, message.Trim(), recentHistory, formattedContext);

        if (aiMemoryService is not null)
        {
            try
            {
                await aiMemoryService.ExtractAndStoreFromParentTurnAsync(parentUserId, activeConvId, message.Trim(), recentHistory);
            }
            catch (Exception ex)
            {
                logger?.LogWarning(ex, "Failed to extract parent memory.");
            }
        }

        var buddyMsg = new ParentChatMessage
        {
            ParentUserId = parentUserId,
            ConversationId = activeConvId,
            Sender = "buddy",
            Message = replyText,
            CreatedAt = DateTime.UtcNow.AddSeconds(1)
        };
        db.ParentChatMessages.Add(buddyMsg);
        await db.SaveChangesAsync();

        return new ChatSendMessageResponse
        {
            ConversationId = activeConvId,
            UserMessage = new ChatMessageDto
            {
                Id = parentMsg.Id,
                Sender = parentMsg.Sender,
                Message = parentMsg.Message,
                ConversationId = parentMsg.ConversationId,
                CreatedAt = parentMsg.CreatedAt
            },
            BuddyReply = new ChatMessageDto
            {
                Id = buddyMsg.Id,
                Sender = buddyMsg.Sender,
                Message = buddyMsg.Message,
                ConversationId = buddyMsg.ConversationId,
                CreatedAt = buddyMsg.CreatedAt
            }
        };
    }

    public async Task<ChatHistoryResponse> GetHistoryAsync(string parentUserId, string conversationId)
    {
        var messages = await db.ParentChatMessages
            .Where(m => m.ParentUserId == parentUserId && m.ConversationId == conversationId)
            .OrderBy(m => m.CreatedAt)
            .Select(m => new ChatMessageDto
            {
                Id = m.Id,
                Sender = m.Sender,
                Message = m.Message,
                ConversationId = m.ConversationId,
                CreatedAt = m.CreatedAt
            })
            .ToListAsync();

        return new ChatHistoryResponse
        {
            ConversationId = conversationId,
            Messages = messages
        };
    }

    public async Task<List<ChatConversationSummaryDto>> GetConversationsAsync(string parentUserId)
    {
        var messages = await db.ParentChatMessages
            .Where(m => m.ParentUserId == parentUserId)
            .OrderBy(m => m.CreatedAt)
            .ToListAsync();

        return messages
            .GroupBy(m => m.ConversationId)
            .Select(g =>
            {
                var ordered = g.OrderBy(x => x.CreatedAt).ToList();
                var firstParent = ordered.FirstOrDefault(x => x.Sender == "parent") ?? ordered.First();
                var preview = firstParent.Message.Length > 60
                    ? firstParent.Message[..57] + "..."
                    : firstParent.Message;

                return new ChatConversationSummaryDto
                {
                    ConversationId = g.Key,
                    LastMessagePreview = preview,
                    MessageCount = ordered.Count,
                    StartedAt = ordered.First().CreatedAt,
                    LastMessageAt = ordered.Last().CreatedAt
                };
            })
            .OrderByDescending(c => c.LastMessageAt)
            .ToList();
    }
}
