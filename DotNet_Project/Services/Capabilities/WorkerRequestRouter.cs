using System.Text.RegularExpressions;
using DotNet_Project.DTOs;

namespace DotNet_Project.Services.Capabilities;

public static partial class WorkerRequestRouter
{
    public static string ClassifyFallbackCategory(string message, string role, ConversationContextDto? convContext)
    {
        var lower = (message ?? string.Empty).Trim().ToLowerInvariant();
        if (string.IsNullOrWhiteSpace(lower))
        {
            return WorkerRoutingCategories.OrdinaryConversation;
        }

        // Check safety first using authoritative evaluators
        if (string.Equals(role, "Parent", StringComparison.OrdinalIgnoreCase))
        {
            if (ParentBuddySafetyEvaluator.IsImmediateDanger(message))
                return WorkerRoutingCategories.SafetyCritical;
        }
        else if (BuddySafetyEvaluator.Classify(message) == BuddySafetyTier.ImmediateDanger)
        {
            return WorkerRoutingCategories.SafetyCritical;
        }

        // Application-specific intents MUST never silently fall back to generic conversational replies
        if (ApplicationActionRegex().IsMatch(lower))
        {
            return WorkerRoutingCategories.ApplicationSpecific;
        }

        // If awaiting clarification in active workflow context, treat reply as application-specific
        if (convContext?.PendingClarification is not null)
        {
            return WorkerRoutingCategories.ApplicationSpecific;
        }

        // If a report was recently loaded and parent asks report follow-up questions
        if (convContext?.LastReport is not null && ReportFollowUpRegex().IsMatch(lower))
        {
            return WorkerRoutingCategories.ApplicationSpecific;
        }

        return WorkerRoutingCategories.OrdinaryConversation;
    }

    /// <summary>Parent requests for advice are answered by Parent Buddy using the report guidance.</summary>
    public static bool IsParentAdviceRequest(string message) => ParentAdviceRegex().IsMatch(message ?? string.Empty);

    [GeneratedRegex(
        @"\b(what\s+(?:should|can)\s+i\s+(?:not\s+)?(?:do|avoid|say)|what\s+not\s+to\s+(?:do|say)|how\s+(?:can|should|do)\s+i\s+(?:help|support))\b",
        RegexOptions.IgnoreCase | RegexOptions.Compiled)]
    private static partial Regex ParentAdviceRegex();

    [GeneratedRegex(
        @"\b(weekly\s+insights?|weekly\s+reports?|daily\s+summar(?:y|ies)|daily\s+wellbeing|daily\s+reports?|latest\s+reports?|wellbeing\s+reports?|assessment\s+history|assessments?|mood\s+trends?|most\s+common\s+mood|common\s+mood|how\s+many\s+mood|check-?ins?|linked\s+children|my\s+children|child\s+summary|take\s+me\s+to|navigate\s+to|open\s+(?:the\s+|that\s+)?(?:page|report|dashboard|insights|summary|journal|mood|relaxation|assessment|history)|record\s+(?:my\s+)?mood|log\s+(?:my\s+)?mood|start\s+(?:a\s+)?(?:breathing|grounding|affirmation|assessment)|save\s+(?:my\s+)?journal|write\s+in\s+my\s+journal|journal\s+history|journal\s+entries)\b",
        RegexOptions.IgnoreCase | RegexOptions.Compiled)]
    private static partial Regex ApplicationActionRegex();

    [GeneratedRegex(
        @"\b(report|insight|finding|findings|changed|previous\s+week|last\s+week|compared|discuss\s+with|most\s+common|mood|check-?in|summary|recommend|suggestion|that\s+page|other\s+child)\b",
        RegexOptions.IgnoreCase | RegexOptions.Compiled)]
    private static partial Regex ReportFollowUpRegex();
}
