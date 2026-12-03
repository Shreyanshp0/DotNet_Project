"""Pydantic schemas for the LangChain + LangGraph Main AI Agent (H1)."""

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class IntentType(str, Enum):
    CONVERSATION = "conversation"
    NAVIGATION = "navigation"
    JOURNAL = "journal"
    MOOD = "mood"
    ASSESSMENT = "assessment"
    INSIGHTS = "insights"
    ACTIVITIES = "activities"
    PARENT_DASHBOARD = "parent_dashboard"
    PROFILE = "profile"
    UNKNOWN = "unknown"


class RoutingCategory(str, Enum):
    APPLICATION_SPECIFIC = "application_specific"
    ORDINARY_CONVERSATION = "ordinary_conversation"
    SAFETY_CRITICAL = "safety_critical"
    UNSUPPORTED = "unsupported"


class RoutingStatus(str, Enum):
    EXECUTED = "executed"
    CLARIFICATION_REQUIRED = "clarification_required"
    APPROVAL_REQUIRED = "approval_required"
    EXECUTION_FAILED = "execution_failed"
    WORKER_UNAVAILABLE = "worker_unavailable"
    UNSUPPORTED = "unsupported"
    ORDINARY_CHAT = "ordinary_chat"
    SAFETY_BLOCKED = "safety_blocked"


class NavigationMetadata(BaseModel):
    route: str
    route_key: str | None = None
    child_profile_id: int | None = None
    task_id: str | None = None
    conversation_id: str | None = None
    correlation_id: str | None = None
    requires_confirmation: bool = True


class EvidenceRecord(BaseModel):
    conversation_id: str = ""
    child_profile_id: int | None = None
    child_name: str = ""
    capability_id: str
    report_id: int | None = None
    report_type: str = ""
    date_range: str | None = None
    retrieved_at_utc: str | None = None
    result_state: str = "Success"
    structured_data: dict[str, Any] = Field(default_factory=dict)
    human_summary: str = ""
    source_provenance: str = ""


class TaskStatus(str, Enum):
    RECEIVED = "received"
    UNDERSTANDING = "understanding"
    PLANNING = "planning"
    AWAITING_INFORMATION = "awaiting_information"
    AWAITING_APPROVAL = "awaiting_approval"
    PLANNED = "planned"
    SAFETY_BLOCKED = "safety_blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


class LinkedChildContext(BaseModel):
    child_profile_id: int
    child_name: str
    age_group: str | None = None


class LastReportContext(BaseModel):
    resource_type: str = ""
    resource_id: int | None = None
    report_id: int | None = None
    child_profile_id: int
    child_name: str = ""
    result_state: str = "Success"
    source: str | None = None
    period_start: str | None = None
    period_end: str | None = None
    route_key: str | None = None
    summary: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    retrieved_at_utc: str | None = None


class PendingClarificationContext(BaseModel):
    task_id: str = ""
    intent_type: str = ""
    operation: str = ""
    capability_id: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    missing_information: list[str] = Field(default_factory=list)
    question: str = ""
    created_at_utc: str | None = None


class ConversationContextModel(BaseModel):
    conversation_id: str = ""
    active_child_profile_id: int | None = None
    active_child_name: str | None = None
    last_capability_id: str | None = None
    last_route_key: str | None = None
    last_navigated_route: str | None = None
    navigation_confirmed_at_utc: str | None = None
    last_report: LastReportContext | None = None
    pending_clarification: PendingClarificationContext | None = None
    pending_approval_task_id: str | None = None
    pending_journal_draft: dict[str, Any] | None = None
    is_ended: bool = False
    recent_history: list[dict[str, str]] = Field(default_factory=list)


class AuthenticatedUserContext(BaseModel):
    user_id: str
    user_role: Literal["Child", "Parent"]
    child_profile_id: int | None = None
    authorized_child_ids: list[int] = Field(default_factory=list)
    parent_name: str | None = None
    linked_children: list[LinkedChildContext] = Field(default_factory=list)
    conversation_context: ConversationContextModel | None = None
    execution_token: str | None = None


class MainAgentRequest(BaseModel):
    request_id: str
    correlation_id: str | None = None
    input_text: str
    input_source: Literal["chat", "voice"]
    conversation_id: str | None = None
    voice_session_id: str | None = None
    user_context: AuthenticatedUserContext
    current_route: str | None = None
    page_context: dict[str, Any] | None = None


class IntentResult(BaseModel):
    intent_type: IntentType = IntentType.CONVERSATION
    operation: str = "chat"
    target: str = "buddy"
    parameters: dict[str, Any] = Field(default_factory=dict)
    missing_information: list[str] = Field(default_factory=list)
    requires_clarification: bool = False
    is_action_oriented: bool = False
    is_ambiguous: bool = False
    safety_sensitive: bool = False


class CapabilitySpec(BaseModel):
    capability_id: str
    name: str
    description: str = ""
    allowed_roles: list[str] = Field(default_factory=list)
    required_parameters: list[str] = Field(default_factory=list)
    allowed_parameters: list[str] = Field(default_factory=list)
    requires_confirmation: bool = False
    is_enabled: bool = True
    risk_level: str = "Low"
    version: str = "1.0"
    tags: list[str] = Field(default_factory=list)


class PlanStep(BaseModel):
    step: int
    action: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[int] = Field(default_factory=list)


class ExecutionPlan(BaseModel):
    task_type: str
    steps: list[PlanStep] = Field(default_factory=list)
    requires_approval: bool = False
    approval_reason: str | None = None
    execution_status: str = "planned"


class MainAgentResponse(BaseModel):
    request_id: str
    task_id: str
    task_status: TaskStatus
    intent: IntentResult | None = None
    execution_plan: ExecutionPlan | None = None
    missing_information: list[str] = Field(default_factory=list)
    clarification_question: str | None = None
    requires_approval: bool = False
    approval_reason: str | None = None
    final_response: str
    errors: list[str] = Field(default_factory=list)
