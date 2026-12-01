using System.Text.RegularExpressions;
using DotNet_Project.DTOs;

namespace DotNet_Project.Services;

/// <summary>
/// Turns a child's Buddy messages into topic and safety counts. The result never
/// contains message text, so it is safe to use in parent-facing analysis.
/// </summary>
public static class ConversationSignalAnalyzer
{
    private static readonly (string Theme, Regex Pattern)[] Themes =
    [
        ("School and studies", Words("school|exams?|tests?|homework|stud(?:y|ies|ying)|marks|grades|teachers?|class|padhai")),
        ("Friends and peers", Words("friends?|classmates?|bully|bullied|bullying|left out|dost")),
        ("Family and home", Words("mom|mum|mother|dad|father|parents?|brother|sister|home|family|ghar|mummy|papa")),
        ("Sleep and tiredness", Words("sleep|sleeping|tired|nightmares?|awake|neend")),
        ("Worry and stress", Words("worried|worry|anxious|nervous|stress(?:ed)?|scared|afraid|tension|panic")),
        ("Sadness and loneliness", Words("sad|lonely|alone|cry|crying|upset|hopeless|udaas")),
        ("Anger and frustration", Words("angry|anger|annoyed|frustrated|furious|gussa")),
        ("Positive moments", Words("happy|excited|proud|fun|great|enjoyed|khush"))
    ];

    private static Regex Words(string alternatives) =>
        new($@"\b(?:{alternatives})\b", RegexOptions.IgnoreCase | RegexOptions.Compiled);

    public static ConversationStatistics Analyze(
        IEnumerable<(string ConversationId, string Message)> childMessages,
        int voiceSessionCount)
    {
        var messages = childMessages.ToList();
        var themes = new Dictionary<string, int>();
        var concerning = 0;
        var danger = 0;

        foreach (var (_, message) in messages)
        {
            foreach (var (theme, pattern) in Themes)
            {
                if (pattern.IsMatch(message))
                {
                    themes[theme] = themes.GetValueOrDefault(theme) + 1;
                }
            }

            switch (BuddySafetyEvaluator.Classify(message))
            {
                case BuddySafetyTier.ImmediateDanger: danger++; break;
                case BuddySafetyTier.ConcerningNonImmediate: concerning++; break;
            }
        }

        return new ConversationStatistics
        {
            ChildMessageCount = messages.Count,
            ConversationCount = messages.Select(m => m.ConversationId).Distinct().Count(),
            VoiceSessionCount = voiceSessionCount,
            ThemeCounts = themes,
            ConcerningMessageCount = concerning,
            ImmediateDangerMessageCount = danger
        };
    }
}
