using DotNet_Project.DTOs;
using Microsoft.Extensions.DependencyInjection;

namespace DotNet_Project.Services.Capabilities;

public interface ICapabilityRegistry
{
    CapabilityDefinition? Get(string capabilityId);
    IReadOnlyCollection<CapabilityDefinition> GetAll();
    bool Exists(string capabilityId);
    IReadOnlyCollection<CapabilityDefinition> Query(
        string role,
        CapabilityCategory? category = null,
        string? search = null,
        string? tag = null,
        bool includeDisabled = false);
    IReadOnlyCollection<CapabilityCategory> GetCategoriesForRole(string role);
}

public sealed class CapabilityRegistry : ICapabilityRegistry
{
    private readonly Dictionary<string, CapabilityDefinition> _definitions;

    [ActivatorUtilitiesConstructor]
    public CapabilityRegistry() : this(BuildInitialCatalogue())
    {
    }

    public CapabilityRegistry(IEnumerable<CapabilityDefinition> definitions)
    {
        _definitions = new Dictionary<string, CapabilityDefinition>(StringComparer.OrdinalIgnoreCase);
        foreach (var def in definitions)
        {
            if (!_definitions.TryAdd(def.Id, def))
            {
                throw new InvalidOperationException($"Duplicate capability id '{def.Id}' in registry.");
            }
        }
    }

    public CapabilityDefinition? Get(string capabilityId)
    {
        if (string.IsNullOrWhiteSpace(capabilityId)) return null;
        return _definitions.TryGetValue(capabilityId.Trim(), out var def) ? def : null;
    }

    public IReadOnlyCollection<CapabilityDefinition> GetAll() => _definitions.Values.ToList();

    public bool Exists(string capabilityId) => Get(capabilityId) is not null;

    public IReadOnlyCollection<CapabilityDefinition> Query(
        string role,
        CapabilityCategory? category = null,
        string? search = null,
        string? tag = null,
        bool includeDisabled = false)
    {
        var items = _definitions.Values
            .Where(d => (includeDisabled || d.IsEnabled) &&
                        d.AllowedRoles.Contains(role, StringComparer.OrdinalIgnoreCase));

        if (category.HasValue)
        {
            items = items.Where(d => d.Category == category.Value);
        }

        if (!string.IsNullOrWhiteSpace(tag))
        {
            var t = tag.Trim();
            items = items.Where(d => d.Tags.Any(x => string.Equals(x, t, StringComparison.OrdinalIgnoreCase)));
        }

        if (!string.IsNullOrWhiteSpace(search))
        {
            var q = search.Trim();
            items = items.Where(d =>
                d.Id.Contains(q, StringComparison.OrdinalIgnoreCase) ||
                d.Name.Contains(q, StringComparison.OrdinalIgnoreCase) ||
                (d.Description?.Contains(q, StringComparison.OrdinalIgnoreCase) ?? false) ||
                d.Tags.Any(x => x.Contains(q, StringComparison.OrdinalIgnoreCase)));
        }

        return items.OrderBy(d => d.Category).ThenBy(d => d.Id).ToList();
    }

    public IReadOnlyCollection<CapabilityCategory> GetCategoriesForRole(string role) =>
        Query(role).Select(d => d.Category).Distinct().OrderBy(c => c.ToString()).ToList();

    private static IReadOnlyList<CapabilityDefinition> BuildInitialCatalogue() =>
    [
        new CapabilityDefinition
        {
            Id = "breathing.start",
            Name = "Start Breathing Exercise",
            Description = "Launch a guided breathing exercise in Relaxation Corner.",
            Category = CapabilityCategory.WellbeingExercise,
            RiskLevel = CapabilityRiskLevel.Low,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresConfirmation = false,
            RequiresChildOwnership = true,
            IsEnabled = true,
            Parameters =
            [
                new CapabilityParameterDefinition
                {
                    Name = "style",
                    Type = CapabilityParameterType.Enum,
                    Required = false,
                    AllowedValues = ["Box", "Gentle"]
                },
                new CapabilityParameterDefinition
                {
                    Name = "durationMinutes",
                    Type = CapabilityParameterType.Integer,
                    Required = false,
                    MinValue = 1,
                    MaxValue = 15
                }
            ]
        },
        new CapabilityDefinition
        {
            Id = "game.start",
            Name = "Start Interactive Wellbeing Activity",
            Description = "Start a calming sensory grounding or affirmation activity.",
            Category = CapabilityCategory.WellbeingExercise,
            RiskLevel = CapabilityRiskLevel.Low,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresConfirmation = false,
            RequiresChildOwnership = true,
            IsEnabled = true,
            Parameters =
            [
                new CapabilityParameterDefinition
                {
                    Name = "gameType",
                    Type = CapabilityParameterType.Enum,
                    Required = true,
                    AllowedValues = ["Grounding", "Affirmations"]
                }
            ]
        },
        new CapabilityDefinition
        {
            Id = "journal.draft",
            Name = "Generate Journal Draft",
            Description = "Prepare an optional, editable reflection draft for the child.",
            Category = CapabilityCategory.MoodAndJournal,
            RiskLevel = CapabilityRiskLevel.Low,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresConfirmation = false,
            RequiresChildOwnership = true,
            IsEnabled = true,
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "topic", Type = CapabilityParameterType.String, Required = false, MaxLength = 200 },
                new CapabilityParameterDefinition { Name = "emotion", Type = CapabilityParameterType.String, Required = false, MaxLength = 50 }
            ]
        },
        new CapabilityDefinition
        {
            Id = "journal.submit",
            Name = "Submit Daily Journal Entry",
            Description = "Persist a child's private daily journal entry (requires explicit confirmation).",
            Category = CapabilityCategory.MoodAndJournal,
            RiskLevel = CapabilityRiskLevel.Medium,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresConfirmation = true,
            RequiresChildOwnership = true,
            IsEnabled = true,
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "bestPart", Type = CapabilityParameterType.String, Required = true, MaxLength = 2000 },
                new CapabilityParameterDefinition { Name = "difficultPart", Type = CapabilityParameterType.String, Required = true, MaxLength = 2000 },
                new CapabilityParameterDefinition { Name = "dayDescription", Type = CapabilityParameterType.String, Required = true, MaxLength = 2000 },
                new CapabilityParameterDefinition { Name = "helpRequired", Type = CapabilityParameterType.String, Required = false, MaxLength = 2000 },
                new CapabilityParameterDefinition { Name = "emotion", Type = CapabilityParameterType.String, Required = false, MaxLength = 50 }
            ]
        },
        new CapabilityDefinition
        {
            Id = "mood.record",
            Name = "Record Mood Check-In",
            Description = "Record a child's current mood check-in.",
            Category = CapabilityCategory.MoodAndJournal,
            RiskLevel = CapabilityRiskLevel.Low,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresConfirmation = false,
            RequiresChildOwnership = true,
            IsEnabled = true,
            Parameters =
            [
                new CapabilityParameterDefinition
                {
                    Name = "mood",
                    Type = CapabilityParameterType.Enum,
                    Required = true,
                    AllowedValues = ["Great", "Good", "Okay", "Low", "Worried"]
                },
                new CapabilityParameterDefinition { Name = "reason", Type = CapabilityParameterType.String, Required = false, MaxLength = 300 }
            ]
        },
        new CapabilityDefinition
        {
            Id = "assessment.start",
            Name = "Start Wellbeing Assessment",
            Description = "Begin a 10-question wellbeing reflection check-in (requires confirmation).",
            Category = CapabilityCategory.Assessment,
            RiskLevel = CapabilityRiskLevel.Medium,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresConfirmation = true,
            RequiresChildOwnership = true,
            IsEnabled = true,
            Parameters = []
        },
        new CapabilityDefinition
        {
            Id = "assessment.submit",
            Name = "Submit Wellbeing Assessment",
            Description = "Submit 10 wellbeing check-in answers after explicit child confirmation.",
            Category = CapabilityCategory.Assessment,
            RiskLevel = CapabilityRiskLevel.High,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresConfirmation = true,
            RequiresChildOwnership = true,
            IsEnabled = true,
            Tags = ["assessment", "submit", "write"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["assessmentId", "assessmentDate", "status"] },
            Parameters = []
        },
        new CapabilityDefinition
        {
            Id = "activity.recommend",
            Name = "Recommend Wellbeing Activity",
            Description = "Suggest an optional age-appropriate wellbeing activity for the user or owned child.",
            Category = CapabilityCategory.ActivityRecommendation,
            RiskLevel = CapabilityRiskLevel.Low,
            AllowedRoles = ["Child", "Parent"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy, VoiceModes.ParentBuddy],
            RequiresConfirmation = false,
            RequiresChildOwnership = true,
            IsEnabled = true,
            Parameters =
            [
                new CapabilityParameterDefinition
                {
                    Name = "category",
                    Type = CapabilityParameterType.Enum,
                    Required = false,
                    AllowedValues = ActionItemCategories.All
                },
                new CapabilityParameterDefinition
                {
                    Name = "childProfileId",
                    Type = CapabilityParameterType.Integer,
                    Required = false,
                    MinValue = 1
                }
            ]
        },
        // --- Navigation ---
        new CapabilityDefinition
        {
            Id = "navigation.open_page",
            Name = "Open MindCare Page",
            Description = "Navigate to an approved MindCare route for the user's role.",
            Category = CapabilityCategory.Navigation,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child", "Parent"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy, VoiceModes.ParentBuddy],
            RequiresConfirmation = false,
            IsEnabled = true,
            Tags = ["navigation", "route"],
            OutputSchema = new CapabilityOutputSchema { Description = "Approved destination URL and label.", Fields = ["url", "label"] },
            Parameters =
            [
                new CapabilityParameterDefinition
                {
                    Name = "routeKey",
                    Type = CapabilityParameterType.Enum,
                    Required = true,
                    AllowedValues = ["child_dashboard", "journal", "mood", "child_mood_checkin", "assessment", "child_insights", "child_daily_insights", "relaxation", "child_buddy", "child_voice_buddy", "parent_dashboard", "parent_weekly_insights", "parent_daily_summary", "parent_report", "parent_assessment_history", "parent_buddy", "parent_voice_buddy", "parent_child_details", "demo"]
                },
                new CapabilityParameterDefinition { Name = "childProfileId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "childName", Type = CapabilityParameterType.String, Required = false, MaxLength = 100 }
            ]
        },
        new CapabilityDefinition
        {
            Id = "navigation.open_journal",
            Name = "Open Daily Journal",
            Description = "Open the child's daily journal page.",
            Category = CapabilityCategory.Navigation,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresChildOwnership = true,
            Tags = ["navigation", "journal"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["url"] }
        },
        new CapabilityDefinition
        {
            Id = "navigation.open_mood",
            Name = "Open Mood Check-In",
            Description = "Open the child's mood check-in page.",
            Category = CapabilityCategory.Navigation,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresChildOwnership = true,
            Tags = ["navigation", "mood"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["url"] }
        },
        new CapabilityDefinition
        {
            Id = "navigation.open_insights",
            Name = "Open Wellbeing Insights",
            Description = "Open role-appropriate wellbeing insights.",
            Category = CapabilityCategory.Navigation,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child", "Parent"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy, VoiceModes.ParentBuddy],
            Tags = ["navigation", "insights"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["url"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "childProfileId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 }
            ]
        },
        new CapabilityDefinition
        {
            Id = "navigation.open_parent_dashboard",
            Name = "Open Parent Dashboard",
            Description = "Open the parent's dashboard.",
            Category = CapabilityCategory.Navigation,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Parent"],
            AllowedBuddyModes = [VoiceModes.ParentBuddy],
            Tags = ["navigation", "parent"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["url"] }
        },
        // --- Journal (Read) ---
        new CapabilityDefinition
        {
            Id = "journal.get_entries",
            Name = "Get Journal History",
            Description = "Retrieve the child's own recent journal entries.",
            Category = CapabilityCategory.MoodAndJournal,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresChildOwnership = true,
            Tags = ["journal", "history"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["totalCount", "entries"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "page", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "size", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1, MaxValue = 20 }
            ]
        },
        // --- Mood (Read) ---
        new CapabilityDefinition
        {
            Id = "mood.get_today",
            Name = "Get Today's Mood Check-Ins",
            Description = "Retrieve the child's mood check-ins recorded today (Asia/Kolkata).",
            Category = CapabilityCategory.MoodAndJournal,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresChildOwnership = true,
            Tags = ["mood", "today"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["date", "entries"] }
        },
        new CapabilityDefinition
        {
            Id = "mood.get_trends",
            Name = "Get Mood Trends",
            Description = "Retrieve aggregated mood check-in trends and most common mood for the child.",
            Category = CapabilityCategory.MoodAndJournal,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child", "Parent"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy, VoiceModes.ParentBuddy],
            RequiresChildOwnership = true,
            Tags = ["mood", "trends", "insights"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["totalCheckIns", "mostCommonMood", "moodCounts"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "childProfileId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "childName", Type = CapabilityParameterType.String, Required = false, MaxLength = 100 }
            ]
        },
        // --- Assessment (Read) ---
        new CapabilityDefinition
        {
            Id = "assessment.get_history",
            Name = "Get Assessment History",
            Description = "List submitted wellbeing assessments for the child.",
            Category = CapabilityCategory.Assessment,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child", "Parent"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy, VoiceModes.ParentBuddy],
            RequiresChildOwnership = true,
            Tags = ["assessment", "history"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["totalCount", "items"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "childProfileId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "childName", Type = CapabilityParameterType.String, Required = false, MaxLength = 100 },
                new CapabilityParameterDefinition { Name = "limit", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1, MaxValue = 20 }
            ]
        },
        // --- Insights & Reports ---
        new CapabilityDefinition
        {
            Id = "insights.get_child_summary",
            Name = "Get Child Wellbeing Insights",
            Description = "Retrieve the child's own 7-day wellbeing summary and small wins.",
            Category = CapabilityCategory.InsightsAndReports,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy],
            RequiresChildOwnership = true,
            Tags = ["insights", "child"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["period", "dataCoverage", "smallWins"] }
        },
        new CapabilityDefinition
        {
            Id = "insights.get_weekly",
            Name = "Get Parent Weekly Insights",
            Description = "Retrieve parent-safe weekly wellbeing insights for an owned child.",
            Category = CapabilityCategory.InsightsAndReports,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Parent"],
            AllowedBuddyModes = [VoiceModes.ParentBuddy],
            RequiresChildOwnership = true,
            RequiredContext = ["childProfileId"],
            Tags = ["insights", "weekly", "parent"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["weekStartDate", "weekEndDate", "summary", "findings"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "childProfileId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "childName", Type = CapabilityParameterType.String, Required = false, MaxLength = 100 },
                new CapabilityParameterDefinition { Name = "weekStart", Type = CapabilityParameterType.String, Required = false, MaxLength = 10 },
                new CapabilityParameterDefinition { Name = "comparePrevious", Type = CapabilityParameterType.Boolean, Required = false }
            ]
        },
        new CapabilityDefinition
        {
            Id = "insights.get_daily_summary",
            Name = "Get Parent Daily Wellbeing Summary",
            Description = "Retrieve parent-safe daily wellbeing summary and coverage for an owned child.",
            Category = CapabilityCategory.InsightsAndReports,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Parent"],
            AllowedBuddyModes = [VoiceModes.ParentBuddy],
            RequiresChildOwnership = true,
            RequiredContext = ["childProfileId"],
            Tags = ["insights", "daily", "parent"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["reportDate", "summary", "findings"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "childProfileId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "childName", Type = CapabilityParameterType.String, Required = false, MaxLength = 100 },
                new CapabilityParameterDefinition { Name = "date", Type = CapabilityParameterType.String, Required = false, MaxLength = 10 }
            ]
        },
        new CapabilityDefinition
        {
            Id = "reports.get_latest",
            Name = "Get Latest Wellbeing Report",
            Description = "Retrieve the latest qualitative assessment report for an owned child.",
            Category = CapabilityCategory.InsightsAndReports,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Parent"],
            AllowedBuddyModes = [VoiceModes.ParentBuddy],
            RequiresChildOwnership = true,
            RequiredContext = ["childProfileId"],
            Tags = ["report", "parent"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["assessmentId", "overallPattern", "summary"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "childProfileId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "childName", Type = CapabilityParameterType.String, Required = false, MaxLength = 100 }
            ]
        },
        // --- Parent Management ---
        new CapabilityDefinition
        {
            Id = "parent.get_linked_children",
            Name = "Get Linked Children",
            Description = "List child profiles managed by the authenticated parent.",
            Category = CapabilityCategory.ParentManagement,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Parent"],
            AllowedBuddyModes = [VoiceModes.ParentBuddy],
            Tags = ["parent", "children"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["children"] }
        },
        new CapabilityDefinition
        {
            Id = "parent.get_child_summary",
            Name = "Get Child Profile Summary",
            Description = "Retrieve non-sensitive profile summary for an owned child.",
            Category = CapabilityCategory.ParentManagement,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Parent"],
            AllowedBuddyModes = [VoiceModes.ParentBuddy],
            RequiresChildOwnership = true,
            RequiredContext = ["childProfileId"],
            Tags = ["parent", "child", "profile"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["childProfileId", "childName", "calculatedAge"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "childProfileId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "childName", Type = CapabilityParameterType.String, Required = false, MaxLength = 100 }
            ]
        },
        // --- Profile ---
        new CapabilityDefinition
        {
            Id = "profile.get_current",
            Name = "Get Current Profile",
            Description = "Retrieve basic profile metadata for the authenticated user.",
            Category = CapabilityCategory.Profile,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child", "Parent"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy, VoiceModes.ParentBuddy],
            Tags = ["profile"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["userId", "role", "displayName"] }
        },
        new CapabilityDefinition
        {
            Id = "action_plan.create",
            Name = "Create Wellbeing Action Plan",
            Description = "Create a supportive wellbeing action plan for an owned child (requires confirmation).",
            Category = CapabilityCategory.ParentManagement,
            RiskLevel = CapabilityRiskLevel.Medium,
            AllowedRoles = ["Parent"],
            AllowedBuddyModes = [VoiceModes.ParentBuddy],
            RequiresChildOwnership = true,
            RequiresConfirmation = true,
            IsEnabled = true,
            Tags = ["parent", "action_plan", "write"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["planId", "title", "childProfileId"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "title", Type = CapabilityParameterType.String, Required = true, MaxLength = 200 },
                new CapabilityParameterDefinition { Name = "description", Type = CapabilityParameterType.String, Required = false, MaxLength = 1000 },
                new CapabilityParameterDefinition { Name = "goal", Type = CapabilityParameterType.String, Required = false, MaxLength = 500 },
                new CapabilityParameterDefinition { Name = "childProfileId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "childName", Type = CapabilityParameterType.String, Required = false, MaxLength = 100 }
            ]
        },
        new CapabilityDefinition
        {
            Id = "memory.list",
            Name = "List Saved Memories",
            Description = "List non-sensitive preferences and memories Buddy has saved for the user.",
            Category = CapabilityCategory.Profile,
            RiskLevel = CapabilityRiskLevel.ReadOnly,
            AllowedRoles = ["Child", "Parent"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy, VoiceModes.ParentBuddy],
            IsEnabled = true,
            Tags = ["memory", "list"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["count", "items"] }
        },
        new CapabilityDefinition
        {
            Id = "memory.delete",
            Name = "Delete Saved Memory",
            Description = "Forget a specific saved memory item (requires confirmation).",
            Category = CapabilityCategory.Profile,
            RiskLevel = CapabilityRiskLevel.Medium,
            AllowedRoles = ["Child", "Parent"],
            AllowedBuddyModes = [VoiceModes.ChildBuddy, VoiceModes.ParentBuddy],
            RequiresConfirmation = true,
            IsEnabled = true,
            Tags = ["memory", "delete", "write"],
            OutputSchema = new CapabilityOutputSchema { Fields = ["deleted", "memoryId"] },
            Parameters =
            [
                new CapabilityParameterDefinition { Name = "memoryId", Type = CapabilityParameterType.Integer, Required = false, MinValue = 1 },
                new CapabilityParameterDefinition { Name = "query", Type = CapabilityParameterType.String, Required = false, MaxLength = 200 }
            ]
        }
    ];
}
