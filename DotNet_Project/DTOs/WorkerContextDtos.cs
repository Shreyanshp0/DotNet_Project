using System.Text.Json.Serialization;

namespace DotNet_Project.DTOs;

public sealed class LinkedChildContextDto
{
    [JsonPropertyName("child_profile_id")]
    public int ChildProfileId { get; set; }

    [JsonPropertyName("child_name")]
    public string ChildName { get; set; } = string.Empty;

    [JsonPropertyName("age_group")]
    public string? AgeGroup { get; set; }
}

public sealed class LastReportContextDto
{
    [JsonPropertyName("resource_type")]
    public string ResourceType { get; set; } = string.Empty;

    [JsonPropertyName("resource_id")]
    public int? ResourceId { get; set; }

    [JsonPropertyName("report_id")]
    public int? ReportId { get; set; }

    [JsonPropertyName("child_profile_id")]
    public int ChildProfileId { get; set; }

    [JsonPropertyName("child_name")]
    public string ChildName { get; set; } = string.Empty;

    [JsonPropertyName("result_state")]
    public string ResultState { get; set; } = "Success";

    [JsonPropertyName("source")]
    public string? Source { get; set; }

    [JsonPropertyName("period_start")]
    public string? PeriodStart { get; set; }

    [JsonPropertyName("period_end")]
    public string? PeriodEnd { get; set; }

    [JsonPropertyName("route_key")]
    public string? RouteKey { get; set; }

    [JsonPropertyName("summary")]
    public string Summary { get; set; } = string.Empty;

    [JsonPropertyName("data")]
    public Dictionary<string, object?> Data { get; set; } = new();

    [JsonPropertyName("retrieved_at_utc")]
    public string? RetrievedAtUtc { get; set; }
}

public sealed class PendingClarificationContextDto
{
    [JsonPropertyName("task_id")]
    public string TaskId { get; set; } = string.Empty;

    [JsonPropertyName("intent_type")]
    public string IntentType { get; set; } = string.Empty;

    [JsonPropertyName("operation")]
    public string Operation { get; set; } = string.Empty;

    [JsonPropertyName("capability_id")]
    public string? CapabilityId { get; set; }

    [JsonPropertyName("parameters")]
    public Dictionary<string, object?> Parameters { get; set; } = new();

    [JsonPropertyName("missing_information")]
    public List<string> MissingInformation { get; set; } = new();

    [JsonPropertyName("question")]
    public string Question { get; set; } = string.Empty;

    [JsonPropertyName("created_at_utc")]
    public string? CreatedAtUtc { get; set; }
}

public sealed class ConversationTurnHistoryDto
{
    [JsonPropertyName("sender")]
    public string Sender { get; set; } = string.Empty;

    [JsonPropertyName("message")]
    public string Message { get; set; } = string.Empty;
}

public sealed class ConversationContextDto
{
    [JsonPropertyName("conversation_id")]
    public string ConversationId { get; set; } = string.Empty;

    [JsonPropertyName("active_child_profile_id")]
    public int? ActiveChildProfileId { get; set; }

    [JsonPropertyName("active_child_name")]
    public string? ActiveChildName { get; set; }

    [JsonPropertyName("last_capability_id")]
    public string? LastCapabilityId { get; set; }

    [JsonPropertyName("last_route_key")]
    public string? LastRouteKey { get; set; }

    [JsonPropertyName("last_navigated_route")]
    public string? LastNavigatedRoute { get; set; }

    [JsonPropertyName("navigation_confirmed_at_utc")]
    public string? NavigationConfirmedAtUtc { get; set; }

    [JsonPropertyName("last_report")]
    public LastReportContextDto? LastReport { get; set; }

    [JsonPropertyName("pending_clarification")]
    public PendingClarificationContextDto? PendingClarification { get; set; }

    [JsonPropertyName("pending_approval_task_id")]
    public string? PendingApprovalTaskId { get; set; }

    [JsonPropertyName("is_ended")]
    public bool IsEnded { get; set; }

    [JsonPropertyName("recent_history")]
    public List<ConversationTurnHistoryDto> RecentHistory { get; set; } = new();
}

public sealed class MindCareResolvedContextDto
{
    [JsonPropertyName("user_id")]
    public string UserId { get; set; } = string.Empty;

    [JsonPropertyName("user_role")]
    public string UserRole { get; set; } = string.Empty;

    [JsonPropertyName("auth_source")]
    public string AuthSource { get; set; } = "asp_net_identity";

    [JsonPropertyName("parent_name")]
    public string? ParentName { get; set; }

    [JsonPropertyName("child_profile_id")]
    public int? ChildProfileId { get; set; }

    [JsonPropertyName("authorized_child_ids")]
    public List<int> AuthorizedChildIds { get; set; } = new();

    [JsonPropertyName("linked_children")]
    public List<LinkedChildContextDto> LinkedChildren { get; set; } = new();

    [JsonPropertyName("available_categories")]
    public List<string> AvailableCategories { get; set; } = new();

    [JsonPropertyName("pending_support_requests_count")]
    public int PendingSupportRequestsCount { get; set; }

    [JsonPropertyName("conversation_context")]
    public ConversationContextDto? ConversationContext { get; set; }
}
