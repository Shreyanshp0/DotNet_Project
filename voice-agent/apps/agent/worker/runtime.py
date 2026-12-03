"""Unified H1 + H2 runtime service shared by Text (HTTP) and Voice (MindCareAssistant)."""

import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from apps.agent import safety
from apps.agent.worker.agent import MainAIAgent
from apps.agent.worker.capability_client import CapabilityClient, HttpCapabilityClient
from apps.agent.worker.capability_executor import CapabilityExecutor, HttpCapabilityExecutor
from apps.agent.worker.evidence import (
    EvidenceResponseGenerator,
    build_evidence_from_last_report,
    build_evidence_records,
    deterministic_evidence_response,
)
from apps.agent.worker.orchestrator import WorkerOrchestrator
from apps.agent.worker.orchestrator_schemas import (
    ApprovalDecision,
    ApprovalRequest,
    CapabilityExecutionResult,
    OrchestratorTaskStatus,
    ProgressEvent,
    TaskExecutionResult,
)
from apps.agent.worker.schemas import (
    AuthenticatedUserContext,
    ConversationContextModel,
    EvidenceRecord,
    ExecutionPlan,
    IntentResult,
    IntentType,
    LastReportContext,
    LinkedChildContext,
    MainAgentRequest,
    NavigationMetadata,
    PendingClarificationContext,
    PlanStep,
    RoutingCategory,
    RoutingStatus,
    TaskStatus,
)
from apps.agent.worker.workflow_persistence import HttpWorkflowStateStore, WorkflowStateStore

logger = logging.getLogger("mindcare-worker-runtime")

_APPROVED_NAV_ROUTES: frozenset[str] = frozenset({
    "/Child/Index",
    "/Child/Journal",
    "/Child/Mood",
    "/Child/MoodCheckIn",
    "/Child/Insights",
    "/Child/DailyInsights",
    "/Child/Relaxation",
    "/Child/Buddy",
    "/Child/VoiceBuddy",
    "/Assessment/Index",
    "/Parent/Index",
    "/Parent/WeeklyInsights",
    "/Parent/DailyWellbeingSummary",
    "/Parent/Report",
    "/Parent/History",
    "/Parent/Buddy",
    "/Parent/VoiceBuddy",
    "/Parent/ChildDetails",
    "/Parent/DailyActivity",
    "/Home/Demo",
})


class WorkerTurnResponse(BaseModel):
    request_id: str
    task_id: str
    task_status: str
    handled_by_worker: bool = False
    routing_category: RoutingCategory = RoutingCategory.ORDINARY_CONVERSATION
    routing_status: RoutingStatus = RoutingStatus.ORDINARY_CHAT
    correlation_id: str | None = None
    requires_information: bool = False
    missing_information: list[str] = Field(default_factory=list)
    clarification_question: str | None = None
    requires_approval: bool = False
    approval_request: ApprovalRequest | None = None
    progress_events: list[ProgressEvent] = Field(default_factory=list)
    step_results: dict[str, CapabilityExecutionResult] = Field(default_factory=dict)
    navigation_route: str | None = None
    navigation_metadata: NavigationMetadata | None = None
    evidence_used: list[EvidenceRecord] = Field(default_factory=list)
    final_response: str = ""
    errors: list[str] = Field(default_factory=list)
    updated_context: ConversationContextModel | None = None


_CAPABILITY_TO_ROUTE_KEY: dict[str, str] = {
    "insights.get_weekly": "parent_weekly_insights",
    "insights.get_daily_summary": "parent_daily_summary",
    "reports.get_latest": "parent_report",
    "assessment.get_history": "parent_assessment_history",
    "mood.get_trends": "parent_weekly_insights",
    "parent.get_child_summary": "parent_dashboard",
    "parent.get_linked_children": "parent_dashboard",
    "insights.get_child_summary": "child_insights",
    "journal.draft": "journal",
    "journal.submit": "journal",
    "journal.get_entries": "journal",
    "mood.record": "mood",
    "mood.get_today": "mood",
    "assessment.start": "assessment",
}

_CHILD_SENSITIVE_CAPABILITIES: frozenset[str] = frozenset({
    "insights.get_weekly",
    "insights.get_daily_summary",
    "reports.get_latest",
    "assessment.get_history",
    "mood.get_trends",
    "parent.get_child_summary",
})

_NON_NAME_WORDS: frozenset[str] = frozenset({
    "the", "my", "his", "her", "their", "a", "an", "this", "that",
    "weekly", "daily", "latest", "insights", "insight", "report", "summary",
    "mood", "assessment", "history", "page", "today", "yesterday", "me", "us",
})

_APP_REQUEST_RE = re.compile(
    r"\b(weekly\s+insights?|weekly\s+reports?|daily\s+summar(?:y|ies)|daily\s+wellbeing|daily\s+reports?|"
    r"latest\s+reports?|wellbeing\s+reports?|assessment\s+history|assessments?|mood\s+trends?|"
    r"most\s+common\s+mood|common\s+mood|how\s+many\s+mood|check-?ins?|linked\s+children|"
    r"my\s+children|child\s+summary|take\s+me\s+to|navigate\s+to|"
    r"open\s+(?:the\s+|that\s+)?(?:page|report|dashboard|insights|summary|journal|mood|relaxation|assessment|history)|"
    r"record\s+(?:my\s+)?mood|log\s+(?:my\s+)?mood|start\s+(?:a\s+)?(?:breathing|grounding|affirmation|assessment)|"
    r"save\s+(?:my\s+)?journal|write\s+in\s+my\s+journal|journal\s+history|journal\s+entries)\b",
    re.IGNORECASE,
)

_REPORT_FOLLOWUP_RE = re.compile(
    r"\b(common\s+mood|most\s+mood|predominant\s+mood|how\s+many\s+mood|mood\s+check-?ins?|"
    r"changed\s+compared|previous\s+week|last\s+week|important\s+findings?|observations?|"
    r"tell\s+me\s+more\s+about|about\s+(?:his|her|the)\s+report|what\s+is\s+in\s+(?:the\s+)?report|"
    r"what\s+should\s+i\s+discuss|discuss\s+with\s+(?:him|her)|areas\s+for\s+support|recommendations?)\b",
    re.IGNORECASE,
)


def _normalize_nav_route_key(raw_key: str, input_text: str, user_role: str) -> str:
    """Map natural-language or alias route keys to exact ASP.NET NavigationOpenPageHandler keys."""
    rk = (raw_key or "").strip().lower().replace("-", "_").replace(" ", "_")
    text_low = (input_text or "").lower()
    is_parent = user_role == "Parent"

    aliases: dict[str, str] = {
        "daily_insights": "parent_daily_summary" if is_parent else "child_daily_insights",
        "child_daily_insights": "child_daily_insights",
        "parent_daily_insights": "parent_daily_summary",
        "daily_summary": "parent_daily_summary" if is_parent else "child_daily_insights",
        "daily_wellbeing": "parent_daily_summary" if is_parent else "child_daily_insights",
        "daily_wellbeing_summary": "parent_daily_summary" if is_parent else "child_daily_insights",
        "weekly_insights": "parent_weekly_insights" if is_parent else "child_insights",
        "weekly_summary": "parent_weekly_insights" if is_parent else "child_insights",
        "assessment_history": "parent_assessment_history" if is_parent else "assessment",
        "history": "parent_assessment_history" if is_parent else "assessment",
        "dashboard": "parent_dashboard" if is_parent else "child_dashboard",
        "home": "parent_dashboard" if is_parent else "child_dashboard",
        "report": "parent_report" if is_parent else "child_insights",
        "latest_report": "parent_report" if is_parent else "child_insights",
        "buddy": "parent_buddy" if is_parent else "child_buddy",
        "demo": "demo",
        "capabilities": "demo",
        "capabilities_page": "demo",
    }
    if rk in aliases:
        return aliases[rk]
    if rk:
        return rk

    if "demo" in text_low or "capabilit" in text_low:
        return "demo"
    if "assessment" in text_low or "check-in" in text_low or "checkin" in text_low or "history" in text_low:
        return "parent_assessment_history" if is_parent else "assessment"
    if "journal" in text_low and not is_parent:
        return "journal"
    if "mood" in text_low and not is_parent:
        return "mood"
    if "relax" in text_low and not is_parent:
        return "relaxation"
    if "daily" in text_low:
        return "parent_daily_summary" if is_parent else "child_daily_insights"
    if "weekly" in text_low:
        return "parent_weekly_insights" if is_parent else "child_insights"
    if "report" in text_low:
        return "parent_report"
    if "dashboard" in text_low:
        return "parent_dashboard" if is_parent else "child_dashboard"
    return ""


def _is_approved_nav_route(route: str | None) -> bool:
    if not isinstance(route, str) or not route.strip():
        return False
    path = route.strip().split("?", 1)[0]
    return path in _APPROVED_NAV_ROUTES


def _is_application_specific_text(text: str, conv_ctx: ConversationContextModel | None = None) -> bool:
    clean = (text or "").strip()
    if not clean:
        return False
    if _APP_REQUEST_RE.search(clean):
        return True
    if conv_ctx is not None and conv_ctx.last_report is not None and _REPORT_FOLLOWUP_RE.search(clean):
        return True
    return False


def _is_report_followup_question(
    text: str,
    intent: IntentResult | None,
    conv_ctx: ConversationContextModel,
) -> bool:
    if conv_ctx.last_report is None:
        return False
    if intent is not None and intent.operation == "report_followup":
        return True
    return bool(_REPORT_FOLLOWUP_RE.search(text or ""))


def _extract_nav_metadata(
    res: TaskExecutionResult,
    conversation_id: str,
    correlation_id: str,
) -> tuple[str | None, NavigationMetadata | None]:
    for step_res in res.step_results.values():
        if step_res.success and isinstance(step_res.result_data, dict):
            route = step_res.result_data.get("route")
            if isinstance(route, str) and _is_approved_nav_route(route):
                child_id = step_res.result_data.get("childProfileId")
                return route, NavigationMetadata(
                    route=route,
                    route_key=str(step_res.result_data.get("page") or "") or None,
                    child_profile_id=child_id if isinstance(child_id, int) else None,
                    task_id=res.task_id,
                    conversation_id=conversation_id,
                    correlation_id=correlation_id,
                    requires_confirmation=True,
                )
    return None, None


class WorkerRuntimeService:
    """Single shared pipeline: H1 MainAIAgent -> H2 WorkerOrchestrator -> H4 ActionExecutor."""

    def __init__(
        self,
        capability_client: CapabilityClient | None = None,
        executor: CapabilityExecutor | None = None,
        state_store: WorkflowStateStore | None = None,
        main_agent: MainAIAgent | None = None,
        base_url: str | None = None,
        service_token: str | None = None,
        evidence_generator: EvidenceResponseGenerator | None = None,
    ) -> None:
        resolved_url = base_url or os.getenv("MINDCARE_API_BASE_URL", "http://localhost:5000")
        resolved_tok = service_token if service_token is not None else os.getenv("MINDCARE_SERVICE_TOKEN", "")
        self._capability_client = capability_client or HttpCapabilityClient(resolved_url, resolved_tok)
        self._executor = executor or HttpCapabilityExecutor(resolved_url, resolved_tok)
        self._state_store = state_store or HttpWorkflowStateStore(resolved_url, resolved_tok)
        self._main_agent = main_agent or MainAIAgent(capability_client=self._capability_client)
        self._orchestrator = WorkerOrchestrator(
            executor=self._executor,
            state_store=self._state_store,
        )
        self._evidence_generator = evidence_generator or EvidenceResponseGenerator()
        self._conv_context: dict[str, ConversationContextModel] = {}

    def _resolve_authoritative_conv_id(self, request: MainAgentRequest) -> str:
        candidates = [
            request.conversation_id,
            request.user_context.conversation_context.conversation_id
            if request.user_context.conversation_context
            else None,
        ]
        for raw in candidates:
            trimmed = (raw or "").strip()
            if trimmed and trimmed.lower() != "default":
                return trimmed
        # Never fall back to literal "default"; scope to request/user identity if caller omitted it.
        if request.voice_session_id and request.voice_session_id.strip():
            return f"vconv-{request.voice_session_id.strip()[:24]}"
        return f"uconv-{request.user_context.user_id[:24]}-{request.request_id[:10]}"

    def _get_conv_context(self, request: MainAgentRequest) -> tuple[str, str, ConversationContextModel]:
        conv_id = self._resolve_authoritative_conv_id(request)
        conv_key = f"{request.user_context.user_id}:{conv_id}"
        durable = request.user_context.conversation_context
        cached = self._conv_context.get(conv_key)
        if durable is not None:
            if durable.is_ended:
                ctx = ConversationContextModel(conversation_id=conv_id, is_ended=True)
                self._conv_context[conv_key] = ctx
                return conv_key, conv_id, ctx
            ctx = durable.model_copy(deep=True)
            ctx.conversation_id = conv_id
            if cached is not None and not cached.is_ended:
                if ctx.active_child_profile_id is None and cached.active_child_profile_id is not None:
                    ctx.active_child_profile_id = cached.active_child_profile_id
                    ctx.active_child_name = cached.active_child_name
                if ctx.last_report is None and cached.last_report is not None:
                    ctx.last_report = cached.last_report
                if not ctx.last_route_key and cached.last_route_key:
                    ctx.last_route_key = cached.last_route_key
                if ctx.pending_clarification is None and cached.pending_clarification is not None:
                    ctx.pending_clarification = cached.pending_clarification
        elif cached is not None:
            ctx = cached.model_copy(deep=True)
            ctx.conversation_id = conv_id
        else:
            ctx = ConversationContextModel(conversation_id=conv_id)

        if request.user_context.user_role == "Parent" and request.user_context.authorized_child_ids:
            if ctx.active_child_profile_id is not None and ctx.active_child_profile_id not in request.user_context.authorized_child_ids:
                ctx.active_child_profile_id = None
                ctx.active_child_name = None
                ctx.last_report = None

        self._conv_context[conv_key] = ctx
        return conv_key, conv_id, ctx

    @staticmethod
    def _match_linked_child(text: str, linked: list[LinkedChildContext]) -> tuple[list[LinkedChildContext], str | None]:
        """Match linked children by full or first name. Returns (matches, unknown_named_child)."""
        clean = (text or "").strip()
        if not clean or not linked:
            return [], None

        lower = clean.lower()
        exact_matches: list[LinkedChildContext] = []
        first_name_matches: list[LinkedChildContext] = []

        for child in linked:
            full = child.child_name.strip().lower()
            if not full:
                continue
            if re.search(rf"\b{re.escape(full)}\b", lower):
                exact_matches.append(child)
                continue
            first = full.split()[0]
            if len(first) >= 2 and re.search(rf"\b{re.escape(first)}\b", lower):
                first_name_matches.append(child)

        matches = exact_matches or first_name_matches
        if matches:
            return matches, None

        m = re.search(r"\b(?:of|for)\s+([A-Z][a-z]{1,30})\b", clean)
        if m:
            candidate = m.group(1)
            if candidate.lower() not in _NON_NAME_WORDS:
                return [], candidate
        return [], None

    def _resolve_parent_child(
        self,
        input_text: str,
        user_ctx: AuthenticatedUserContext,
        conv_ctx: ConversationContextModel,
        param_child_name: str | None = None,
    ) -> tuple[int | None, str | None, str | None]:
        """Returns (child_profile_id, child_name, clarification_or_error_message)."""
        if user_ctx.user_role != "Parent":
            return user_ctx.child_profile_id, None, None

        linked = list(user_ctx.linked_children or [])
        lower = (input_text or "").lower()

        if re.search(r"\b(the\s+)?other\s+child\b", lower) and len(linked) >= 2:
            others = [c for c in linked if c.child_profile_id != conv_ctx.active_child_profile_id]
            if others:
                chosen = others[0]
                return chosen.child_profile_id, chosen.child_name, None

        search_text = f"{param_child_name or ''} {input_text}".strip()
        matches, unknown_name = self._match_linked_child(search_text, linked)

        if len(matches) == 1:
            return matches[0].child_profile_id, matches[0].child_name, None
        if len(matches) > 1:
            names = ", ".join(m.child_name for m in matches)
            return None, None, f"I found multiple children matching that name ({names}). Which child did you mean?"
        if unknown_name:
            return None, None, f"I couldn't find a child named {unknown_name} among your linked MindCare accounts."

        if not linked:
            if user_ctx.child_profile_id and (
                not user_ctx.authorized_child_ids or user_ctx.child_profile_id in user_ctx.authorized_child_ids
            ):
                return user_ctx.child_profile_id, conv_ctx.active_child_name, None
            return None, None, None

        if conv_ctx.active_child_profile_id is not None:
            matched_active = next(
                (c for c in linked if c.child_profile_id == conv_ctx.active_child_profile_id), None
            )
            if matched_active is not None:
                return matched_active.child_profile_id, matched_active.child_name, None

        if user_ctx.child_profile_id is not None:
            matched_ctx_child = next(
                (c for c in linked if c.child_profile_id == user_ctx.child_profile_id), None
            )
            if matched_ctx_child is not None:
                return matched_ctx_child.child_profile_id, matched_ctx_child.child_name, None

        if len(linked) == 1:
            return linked[0].child_profile_id, linked[0].child_name, None

        return None, None, None

    async def _finalize_orchestrator_turn(
        self,
        request: MainAgentRequest,
        conv_key: str,
        conv_id: str,
        corr_id: str,
        conv_ctx: ConversationContextModel,
        orch_res: TaskExecutionResult,
        resolved_child_id: int | None,
        resolved_child_name: str | None,
    ) -> WorkerTurnResponse:
        self._record_turn_context(conv_key, conv_ctx, orch_res, resolved_child_id, resolved_child_name)
        base = self._from_orchestrator(orch_res, conv_ctx)
        evidence_records = build_evidence_records(
            conv_id,
            orch_res.step_results,
            conv_ctx.active_child_profile_id or resolved_child_id,
            conv_ctx.active_child_name or resolved_child_name,
        )
        nav_route, nav_meta = _extract_nav_metadata(orch_res, conv_id, corr_id)
        base.correlation_id = corr_id
        base.routing_category = RoutingCategory.APPLICATION_SPECIFIC
        base.evidence_used = evidence_records
        base.navigation_route = nav_route or base.navigation_route
        base.navigation_metadata = nav_meta

        if orch_res.task_status == OrchestratorTaskStatus.AWAITING_INFORMATION:
            base.routing_status = RoutingStatus.CLARIFICATION_REQUIRED
        elif orch_res.task_status == OrchestratorTaskStatus.AWAITING_APPROVAL:
            base.routing_status = RoutingStatus.APPROVAL_REQUIRED
        elif orch_res.task_status == OrchestratorTaskStatus.FAILED or any(
            not s.success for s in orch_res.step_results.values()
        ):
            base.routing_status = RoutingStatus.EXECUTION_FAILED
            base.final_response = deterministic_evidence_response(
                request.input_text, evidence_records, base.final_response
            )
        elif orch_res.task_status == OrchestratorTaskStatus.COMPLETED:
            base.routing_status = RoutingStatus.EXECUTED
            if nav_meta is not None:
                child_label = f" for {conv_ctx.active_child_name}" if conv_ctx.active_child_name else ""
                page_label = (nav_meta.route_key or nav_meta.route).replace("_", " ")
                base.final_response = f"Opening {page_label}{child_label} now."
            elif evidence_records:
                grounded, _ = await self._evidence_generator.generate(
                    question=request.input_text,
                    records=evidence_records,
                    user_role=request.user_context.user_role,
                    recent_history=conv_ctx.recent_history,
                    fallback_text=base.final_response,
                )
                if grounded:
                    base.final_response = grounded

        self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, base)
        return base

    _VALID_ASSESSMENT_ANSWERS: dict[str, str] = {
        "never": "Never", "1": "Never",
        "rarely": "Rarely", "2": "Rarely",
        "sometimes": "Sometimes", "3": "Sometimes",
        "often": "Often", "4": "Often",
        "always": "Always", "5": "Always",
    }

    async def _handle_guided_turn(
        self,
        request: MainAgentRequest,
        conv_key: str,
        conv_id: str,
        corr_id: str,
        conv_ctx: ConversationContextModel,
    ) -> WorkerTurnResponse | None:
        pending = conv_ctx.pending_clarification
        if pending is None or pending.capability_id not in ("guided.journal", "guided.assessment"):
            return None

        text = (request.input_text or "").strip()
        if re.search(r"\b(cancel|stop|quit|never\s*mind)\b", text, re.I):
            conv_ctx.pending_clarification = None
            return WorkerTurnResponse(
                request_id=request.request_id,
                task_id=pending.task_id or f"guided-{request.request_id}",
                task_status=OrchestratorTaskStatus.CANCELLED.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.EXECUTED,
                correlation_id=corr_id,
                final_response="No problem, we can pause that whenever you like.",
                updated_context=conv_ctx,
            )

        # Escape stale guided flow if the user clearly switched topics (e.g. asking about assessment or navigation)
        if pending.capability_id == "guided.journal" and re.search(
            r"\b(assessment|check-?in|what\s+should\s+i\s+put|often\s+or\s+always|navigate|go\s+to|take\s+me\s+to|open\s+the|insights|breathing|what\s+can\s+you\s+do)\b",
            text,
            re.I,
        ):
            conv_ctx.pending_clarification = None
            return None

        params = dict(pending.parameters or {})
        if pending.capability_id == "guided.journal":
            step = str(params.get("step") or "bestPart")
            if step == "bestPart":
                params["bestPart"] = text
                params["step"] = "difficultPart"
                q = "Thanks for sharing that. Was there anything that felt hard or tricky today?"
            elif step == "difficultPart":
                params["difficultPart"] = text
                params["step"] = "dayDescription"
                q = "Got it. How would you describe your day overall in a sentence or two?"
            else:
                params["dayDescription"] = text
                conv_ctx.pending_clarification = None
                submit_params = {
                    "bestPart": str(params.get("bestPart") or ""),
                    "difficultPart": str(params.get("difficultPart") or ""),
                    "dayDescription": str(params.get("dayDescription") or ""),
                }
                draft_params = {"topic": submit_params["bestPart"][:100]}
                conv_ctx.pending_journal_draft = dict(submit_params)
                plan = ExecutionPlan(
                    task_type="journal.submit",
                    requires_approval=True,
                    steps=[
                        PlanStep(step=1, action="journal.draft", description="Prepare journal draft", parameters=draft_params),
                        PlanStep(step=2, action="journal.submit", description="Save your daily journal entry", parameters=submit_params, depends_on=[1]),
                    ],
                )
                orch_res = await self._orchestrator.start_task(
                    plan=plan,
                    user_context=request.user_context,
                    request_id=request.request_id,
                    conversation_id=conv_id,
                    voice_session_id=request.voice_session_id,
                    task_id=pending.task_id or None,
                )
                return await self._finalize_orchestrator_turn(
                    request, conv_key, conv_id, corr_id, conv_ctx, orch_res,
                    request.user_context.child_profile_id, None,
                )

            pending.parameters = params
            pending.question = q
            return WorkerTurnResponse(
                request_id=request.request_id,
                task_id=pending.task_id,
                task_status=OrchestratorTaskStatus.AWAITING_INFORMATION.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.CLARIFICATION_REQUIRED,
                correlation_id=corr_id,
                requires_information=True,
                missing_information=[params["step"]],
                clarification_question=q,
                final_response=q,
                updated_context=conv_ctx,
            )

        # guided.assessment
        questions: list[dict[str, Any]] = list(params.get("questions") or [])
        answers: list[dict[str, Any]] = list(params.get("answers") or [])
        idx = int(params.get("idx") or 0)
        matched_ans = next(
            (v for k, v in self._VALID_ASSESSMENT_ANSWERS.items() if re.search(rf"\b{k}\b", text, re.I)),
            None,
        )
        if matched_ans is None:
            q_text = questions[idx].get("text", "") if idx < len(questions) else ""
            retry_q = f"Please answer with Never, Rarely, Sometimes, Often, or Always. Question {idx + 1} of {len(questions)}: {q_text}"
            return WorkerTurnResponse(
                request_id=request.request_id,
                task_id=pending.task_id,
                task_status=OrchestratorTaskStatus.AWAITING_INFORMATION.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.CLARIFICATION_REQUIRED,
                correlation_id=corr_id,
                requires_information=True,
                missing_information=["answer"],
                clarification_question=retry_q,
                final_response=retry_q,
                updated_context=conv_ctx,
            )

        cur_q = questions[idx]
        answers.append({
            "questionId": cur_q.get("questionId", idx + 1),
            "questionText": cur_q.get("text", ""),
            "answer": matched_ans,
        })
        idx += 1
        if idx < len(questions):
            params["answers"] = answers
            params["idx"] = idx
            next_q = f"Question {idx + 1} of {len(questions)}: {questions[idx].get('text', '')} (Never, Rarely, Sometimes, Often, or Always)"
            pending.parameters = params
            pending.question = next_q
            return WorkerTurnResponse(
                request_id=request.request_id,
                task_id=pending.task_id,
                task_status=OrchestratorTaskStatus.AWAITING_INFORMATION.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.CLARIFICATION_REQUIRED,
                correlation_id=corr_id,
                requires_information=True,
                missing_information=["answer"],
                clarification_question=next_q,
                final_response=next_q,
                updated_context=conv_ctx,
            )

        conv_ctx.pending_clarification = None
        submit_plan = ExecutionPlan(
            task_type="assessment.submit",
            requires_approval=True,
            steps=[
                PlanStep(step=1, action="assessment.submit", description="Submit your 10-question wellbeing check-in", parameters={"answers": answers})
            ],
        )
        orch_res = await self._orchestrator.start_task(
            plan=submit_plan,
            user_context=request.user_context,
            request_id=request.request_id,
            conversation_id=conv_id,
            voice_session_id=request.voice_session_id,
            task_id=pending.task_id or None,
        )
        return await self._finalize_orchestrator_turn(
            request, conv_key, conv_id, corr_id, conv_ctx, orch_res,
            request.user_context.child_profile_id, None,
        )

    @staticmethod
    def _is_capabilities_help_question(input_text: str) -> bool:
        low = (input_text or "").strip().lower()
        return bool(
            re.search(
                r"\b(what\s+(all\s+)?can\s+you\s+do|what\s+are\s+your\s+capabilities|how\s+can\s+you\s+help|what\s+features\s+do\s+you\s+have|show\s+your\s+capabilities)\b",
                low,
            )
        )

    async def _build_capabilities_help_reply(self, user_ctx: AuthenticatedUserContext) -> str:
        discovered_names: list[str] = []
        try:
            specs = await self._capability_client.discover_capabilities(
                user_context=user_ctx,
                intent=IntentResult(intent_type=IntentType.CONVERSATION, operation="help"),
                page_context=None,
            )
            discovered_names = [s.name for s in specs if s.is_enabled and s.name]
        except Exception:
            discovered_names = []

        if user_ctx.user_role == "Parent":
            summary = (
                "I'm Nidhi, your MindCare Parent Buddy. I can fetch your child's weekly and daily wellbeing insights, "
                "compare this week to last week, check mood trends, assessment history, and latest reports, "
                "create wellbeing action plans (with your confirmation), remember or forget preferences, "
                "and navigate you to any parent page or the Demo & Capabilities page."
            )
        else:
            summary = (
                "I'm your MindCare Buddy. I can chat with you in English, Hindi, or Hinglish, "
                "guide you through writing a journal entry or a 10-question wellbeing check-in, "
                "record your mood, start breathing exercises or calming games like Grounding, "
                "remember or forget preferences you share, and open your MindCare pages or the Demo & Capabilities page."
            )
        if discovered_names:
            summary += f" Available tools right now include: {', '.join(discovered_names[:8])}."
        return summary

    async def handle_turn(self, request: MainAgentRequest) -> WorkerTurnResponse:
        corr_id = request.correlation_id or f"corr-{uuid.uuid4().hex[:12]}"
        conv_key, conv_id, conv_ctx = self._get_conv_context(request)

        # Safety takes precedence over all workflows
        if safety.classify_utterance(request.input_text) == safety.SafetyTier.IMMEDIATE_DANGER:
            mode = "ParentBuddy" if request.user_context.user_role == "Parent" else "ChildBuddy"
            res = WorkerTurnResponse(
                request_id=request.request_id,
                task_id=f"safety-{request.request_id}",
                task_status=OrchestratorTaskStatus.COMPLETED.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.SAFETY_CRITICAL,
                routing_status=RoutingStatus.SAFETY_BLOCKED,
                correlation_id=corr_id,
                final_response=safety.immediate_danger_response(mode),
                updated_context=conv_ctx,
            )
            self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
            return res

        # 0. Resume active guided journaling / guided 10-question check-in if in progress
        guided_res = await self._handle_guided_turn(request, conv_key, conv_id, corr_id, conv_ctx)
        if guided_res is not None:
            self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, guided_res)
            return guided_res

        # 0b. Answer "what can you do?" / capability discovery questions directly
        if self._is_capabilities_help_question(request.input_text):
            help_reply = await self._build_capabilities_help_reply(request.user_context)
            conv_ctx.last_route_key = "demo"
            res = WorkerTurnResponse(
                request_id=request.request_id,
                task_id=f"help-{request.request_id}",
                task_status=OrchestratorTaskStatus.COMPLETED.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.EXECUTED,
                correlation_id=corr_id,
                final_response=help_reply,
                updated_context=conv_ctx,
            )
            self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
            return res

        # 0c. Start guided journaling deterministically when child asks to write/help with journal
        if (
            request.user_context.user_role == "Child"
            and re.search(r"\b(help\s+me\s+(?:write|diet)\s+(?:my\s+)?journal|write\s+(?:my\s+)?journal)\b", request.input_text, re.I)
            and not re.search(r"\b(open|go\s+to|navigate|take\s+me)\b", request.input_text, re.I)
        ):
            q = "I'd love to help you write your journal. First, what was the best part of your day?"
            conv_ctx.pending_clarification = PendingClarificationContext(
                task_id=f"guided-j-{request.request_id}",
                intent_type="journal",
                operation="guided_entry",
                capability_id="guided.journal",
                parameters={"step": "bestPart"},
                missing_information=["bestPart"],
                question=q,
                created_at_utc=datetime.now(timezone.utc).isoformat(),
            )
            res = WorkerTurnResponse(
                request_id=request.request_id,
                task_id=conv_ctx.pending_clarification.task_id,
                task_status=OrchestratorTaskStatus.AWAITING_INFORMATION.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.CLARIFICATION_REQUIRED,
                correlation_id=corr_id,
                requires_information=True,
                missing_information=["bestPart"],
                clarification_question=q,
                final_response=q,
                updated_context=conv_ctx,
            )
            self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
            return res

        # 1. Resume pending clarification if one is waiting (e.g. parent replied "Shreyansh.")
        if conv_ctx.pending_clarification is not None and request.user_context.user_role == "Parent":
            pending = conv_ctx.pending_clarification
            if any(m in ("childProfileId", "childName", "child") for m in pending.missing_information) or not pending.missing_information:
                resolved_id, resolved_name, child_err = self._resolve_parent_child(
                    request.input_text, request.user_context, conv_ctx
                )
                if child_err:
                    res = WorkerTurnResponse(
                        request_id=request.request_id,
                        task_id=pending.task_id or f"clarify-{request.request_id}",
                        task_status=OrchestratorTaskStatus.AWAITING_INFORMATION.value,
                        handled_by_worker=True,
                        routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                        routing_status=RoutingStatus.CLARIFICATION_REQUIRED,
                        correlation_id=corr_id,
                        requires_information=True,
                        missing_information=pending.missing_information or ["childProfileId"],
                        clarification_question=child_err,
                        final_response=child_err,
                        updated_context=conv_ctx,
                    )
                    self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
                    return res
                if resolved_id is not None and pending.capability_id:
                    conv_ctx.active_child_profile_id = resolved_id
                    conv_ctx.active_child_name = resolved_name
                    conv_ctx.pending_clarification = None
                    updated_user = request.user_context.model_copy(update={"child_profile_id": resolved_id})
                    params = dict(pending.parameters or {})
                    params["childProfileId"] = resolved_id
                    if resolved_name:
                        params["childName"] = resolved_name
                    resume_plan = ExecutionPlan(
                        task_type=pending.capability_id,
                        steps=[
                            PlanStep(
                                step=1,
                                action=pending.capability_id,
                                description=f"Execute {pending.capability_id}",
                                parameters=params,
                            )
                        ],
                    )
                    orch_res = await self._orchestrator.start_task(
                        plan=resume_plan,
                        user_context=updated_user,
                        request_id=request.request_id,
                        conversation_id=conv_id,
                        voice_session_id=request.voice_session_id,
                        task_id=pending.task_id or None,
                    )
                    return await self._finalize_orchestrator_turn(
                        request, conv_key, conv_id, corr_id, conv_ctx, orch_res, resolved_id, resolved_name
                    )

        # 2. Resolve active child for this turn before running intent/planner
        resolved_child_id, resolved_child_name, child_err = self._resolve_parent_child(
            request.input_text, request.user_context, conv_ctx
        )
        if child_err:
            res = WorkerTurnResponse(
                request_id=request.request_id,
                task_id=f"child-resolve-{request.request_id}",
                task_status=OrchestratorTaskStatus.FAILED.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.EXECUTION_FAILED,
                correlation_id=corr_id,
                errors=["CHILD_PROFILE_NOT_FOUND"],
                final_response=child_err,
                updated_context=conv_ctx,
            )
            self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
            return res

        effective_user_ctx = request.user_context
        if resolved_child_id is not None:
            conv_ctx.active_child_profile_id = resolved_child_id
            if resolved_child_name:
                conv_ctx.active_child_name = resolved_child_name
            effective_user_ctx = request.user_context.model_copy(update={"child_profile_id": resolved_child_id})

        merged_ctx = dict(request.page_context or {})
        if conv_ctx.last_route_key:
            merged_ctx.setdefault("lastRouteKey", conv_ctx.last_route_key)
        if conv_ctx.last_report is not None:
            merged_ctx.setdefault("lastReportSummary", conv_ctx.last_report.summary)
            merged_ctx.setdefault("lastReportType", conv_ctx.last_report.resource_type)
        if conv_ctx.active_child_name:
            merged_ctx.setdefault("activeChildName", conv_ctx.active_child_name)
        enriched_request = request.model_copy(
            update={"user_context": effective_user_ctx, "conversation_id": conv_id, "page_context": merged_ctx}
        )

        agent_res = await self._main_agent.process(enriched_request)

        # Start guided conversational journaling or 10-question check-in for Child
        if agent_res.intent and request.user_context.user_role == "Child":
            if agent_res.intent.intent_type == IntentType.JOURNAL and agent_res.intent.operation == "guided_entry":
                q = "I'd love to help you write your journal. First, what was the best part of your day?"
                conv_ctx.pending_clarification = PendingClarificationContext(
                    task_id=agent_res.task_id,
                    intent_type="journal",
                    operation="guided_entry",
                    capability_id="guided.journal",
                    parameters={"step": "bestPart"},
                    missing_information=["bestPart"],
                    question=q,
                    created_at_utc=datetime.now(timezone.utc).isoformat(),
                )
                res = WorkerTurnResponse(
                    request_id=request.request_id,
                    task_id=agent_res.task_id,
                    task_status=OrchestratorTaskStatus.AWAITING_INFORMATION.value,
                    handled_by_worker=True,
                    routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                    routing_status=RoutingStatus.CLARIFICATION_REQUIRED,
                    correlation_id=corr_id,
                    requires_information=True,
                    missing_information=["bestPart"],
                    clarification_question=q,
                    final_response=q,
                    updated_context=conv_ctx,
                )
                self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
                return res

            if agent_res.intent.intent_type == IntentType.ASSESSMENT and agent_res.intent.operation == "guided_checkin":
                start_plan = ExecutionPlan(
                    task_type="assessment.start",
                    steps=[PlanStep(step=1, action="assessment.start", description="Load check-in questions", parameters={})],
                )
                start_res = await self._orchestrator.start_task(
                    plan=start_plan,
                    user_context=effective_user_ctx,
                    request_id=request.request_id,
                    conversation_id=conv_id,
                    voice_session_id=request.voice_session_id,
                )
                step0 = next(iter(start_res.step_results.values()), None)
                qs = list((step0.result_data or {}).get("questions") or []) if step0 and step0.success else []
                if qs:
                    first_q = f"Let's do your check-in together. Question 1 of {len(qs)}: {qs[0].get('text', '')} (Never, Rarely, Sometimes, Often, or Always)"
                    conv_ctx.pending_clarification = PendingClarificationContext(
                        task_id=agent_res.task_id,
                        intent_type="assessment",
                        operation="guided_checkin",
                        capability_id="guided.assessment",
                        parameters={"questions": qs, "answers": [], "idx": 0},
                        missing_information=["answer"],
                        question=first_q,
                        created_at_utc=datetime.now(timezone.utc).isoformat(),
                    )
                    res = WorkerTurnResponse(
                        request_id=request.request_id,
                        task_id=agent_res.task_id,
                        task_status=OrchestratorTaskStatus.AWAITING_INFORMATION.value,
                        handled_by_worker=True,
                        routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                        routing_status=RoutingStatus.CLARIFICATION_REQUIRED,
                        correlation_id=corr_id,
                        requires_information=True,
                        missing_information=["answer"],
                        clarification_question=first_q,
                        final_response=first_q,
                        updated_context=conv_ctx,
                    )
                    self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
                    return res

        # Explicitly guard against LLM/validation errors pretending to be ordinary conversation on app requests
        if agent_res.task_status == TaskStatus.FAILED or agent_res.errors:
            # If user asked for explicit navigation (e.g. "open that" or "take me to my daily insights page"), try deterministic nav before failing
            if re.search(r"\b(go\s+to|take\s+me\s+to|navigate\s+(?:me\s+)?to|open\s+(?:that|the\s+[\w\s]*page))\b", request.input_text, re.I):
                inferred_rk = _normalize_nav_route_key("", request.input_text, request.user_context.user_role)
                if not inferred_rk and conv_ctx.last_route_key:
                    inferred_rk = conv_ctx.last_route_key
                if inferred_rk:
                    nav_params: dict[str, Any] = {"routeKey": inferred_rk}
                    if resolved_child_id is not None:
                        nav_params["childProfileId"] = resolved_child_id
                    nav_plan = ExecutionPlan(
                        task_type="navigation.open_page",
                        steps=[PlanStep(step=1, action="navigation.open_page", description="Open the requested MindCare page.", parameters=nav_params)],
                    )
                    orch_res = await self._orchestrator.start_task(
                        plan=nav_plan,
                        user_context=effective_user_ctx,
                        request_id=request.request_id,
                        conversation_id=conv_id,
                        voice_session_id=request.voice_session_id,
                        task_id=agent_res.task_id,
                    )
                    return await self._finalize_orchestrator_turn(
                        request, conv_key, conv_id, corr_id, conv_ctx, orch_res, resolved_child_id, resolved_child_name
                    )

            if _is_application_specific_text(request.input_text, conv_ctx) or (
                agent_res.intent is not None
                and agent_res.intent.intent_type not in (IntentType.CONVERSATION, IntentType.UNKNOWN)
            ):
                res = WorkerTurnResponse(
                    request_id=request.request_id,
                    task_id=agent_res.task_id,
                    task_status=OrchestratorTaskStatus.FAILED.value,
                    handled_by_worker=True,
                    routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                    routing_status=RoutingStatus.EXECUTION_FAILED,
                    correlation_id=corr_id,
                    errors=agent_res.errors or ["WORKER_PLANNING_FAILED"],
                    final_response=(
                        "I couldn't process that MindCare data or navigation request right now. "
                        "Please try again shortly."
                    ),
                    updated_context=conv_ctx,
                )
                self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
                return res

        # Re-check childName from intent parameters if classifier extracted one
        if agent_res.intent and agent_res.intent.parameters.get("childName"):
            cid2, cname2, cerr2 = self._resolve_parent_child(
                request.input_text,
                request.user_context,
                conv_ctx,
                param_child_name=str(agent_res.intent.parameters.get("childName")),
            )
            if cerr2:
                res = WorkerTurnResponse(
                    request_id=request.request_id,
                    task_id=agent_res.task_id,
                    task_status=OrchestratorTaskStatus.FAILED.value,
                    handled_by_worker=True,
                    routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                    routing_status=RoutingStatus.EXECUTION_FAILED,
                    correlation_id=corr_id,
                    errors=["CHILD_PROFILE_NOT_FOUND"],
                    final_response=cerr2,
                    updated_context=conv_ctx,
                )
                self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
                return res
            if cid2 is not None:
                resolved_child_id = cid2
                resolved_child_name = cname2
                conv_ctx.active_child_profile_id = cid2
                if cname2:
                    conv_ctx.active_child_name = cname2
                effective_user_ctx = request.user_context.model_copy(update={"child_profile_id": cid2})

        # Resolve follow-up navigation ("take me to that page" / "open that report") & routeKey aliases
        if agent_res.execution_plan and agent_res.execution_plan.steps:
            last_rk = (conv_ctx.last_report.route_key if conv_ctx.last_report else None) or conv_ctx.last_route_key
            for step in agent_res.execution_plan.steps:
                if step.action == "navigation.open_page":
                    raw_rk = str((step.parameters or {}).get("routeKey") or "").strip().lower()
                    if raw_rk in ("", "that", "that_page", "that_report", "report", "this", "it"):
                        if last_rk:
                            step.parameters["routeKey"] = last_rk
                        else:
                            norm_rk = _normalize_nav_route_key("", request.input_text, request.user_context.user_role)
                            if norm_rk:
                                step.parameters["routeKey"] = norm_rk
                    else:
                        norm_rk = _normalize_nav_route_key(raw_rk, request.input_text, request.user_context.user_role)
                        if norm_rk:
                            step.parameters["routeKey"] = norm_rk
                    if resolved_child_id is not None:
                        step.parameters.setdefault("childProfileId", resolved_child_id)
                elif step.action == "journal.submit" and conv_ctx.pending_journal_draft:
                    for k in ("bestPart", "difficultPart", "dayDescription"):
                        if not step.parameters.get(k) and conv_ctx.pending_journal_draft.get(k):
                            step.parameters[k] = conv_ctx.pending_journal_draft[k]
                elif step.action in _CHILD_SENSITIVE_CAPABILITIES:
                    if resolved_child_id is not None:
                        step.parameters["childProfileId"] = resolved_child_id
                        if resolved_child_name:
                            step.parameters.setdefault("childName", resolved_child_name)
                    if step.action == "insights.get_weekly" and agent_res.intent and agent_res.intent.operation == "compare_weekly":
                        step.parameters["comparePrevious"] = True

        # Handle AWAITING_INFORMATION from MainAIAgent
        if agent_res.task_status == TaskStatus.AWAITING_INFORMATION:
            if (
                agent_res.intent
                and agent_res.intent.intent_type.value == "navigation"
                and (conv_ctx.last_route_key or (conv_ctx.last_report and conv_ctx.last_report.route_key))
            ):
                target_rk = (conv_ctx.last_report.route_key if conv_ctx.last_report else None) or conv_ctx.last_route_key
                nav_params: dict[str, Any] = {"routeKey": target_rk}
                if resolved_child_id is not None:
                    nav_params["childProfileId"] = resolved_child_id
                fallback_plan = ExecutionPlan(
                    task_type="navigation.open_page",
                    steps=[
                        PlanStep(
                            step=1,
                            action="navigation.open_page",
                            description="Open the referenced MindCare page.",
                            parameters=nav_params,
                        )
                    ],
                )
                orch_res = await self._orchestrator.start_task(
                    plan=fallback_plan,
                    user_context=effective_user_ctx,
                    request_id=request.request_id,
                    conversation_id=conv_id,
                    voice_session_id=request.voice_session_id,
                    task_id=agent_res.task_id,
                )
                return await self._finalize_orchestrator_turn(
                    request, conv_key, conv_id, corr_id, conv_ctx, orch_res, resolved_child_id, resolved_child_name
                )

            if agent_res.execution_plan and agent_res.execution_plan.steps and resolved_child_id is not None:
                only_child_missing = all(
                    m in ("childProfileId", "childName", "child") for m in (agent_res.missing_information or [])
                )
                if only_child_missing:
                    orch_res = await self._orchestrator.start_task(
                        plan=agent_res.execution_plan,
                        user_context=effective_user_ctx,
                        request_id=request.request_id,
                        conversation_id=conv_id,
                        voice_session_id=request.voice_session_id,
                        task_id=agent_res.task_id,
                    )
                    return await self._finalize_orchestrator_turn(
                        request, conv_key, conv_id, corr_id, conv_ctx, orch_res, resolved_child_id, resolved_child_name
                    )

            if (
                conv_ctx.pending_journal_draft
                and agent_res.intent
                and agent_res.intent.intent_type == IntentType.JOURNAL
                and any(m in ("bestPart", "difficultPart", "dayDescription") for m in (agent_res.missing_information or []))
            ):
                submit_plan = ExecutionPlan(
                    task_type="journal.submit",
                    requires_approval=True,
                    steps=[
                        PlanStep(
                            step=1,
                            action="journal.submit",
                            description="Save your daily journal entry",
                            parameters=dict(conv_ctx.pending_journal_draft),
                        )
                    ],
                )
                orch_res = await self._orchestrator.start_task(
                    plan=submit_plan,
                    user_context=effective_user_ctx,
                    request_id=request.request_id,
                    conversation_id=conv_id,
                    voice_session_id=request.voice_session_id,
                    task_id=agent_res.task_id,
                )
                return await self._finalize_orchestrator_turn(
                    request, conv_key, conv_id, corr_id, conv_ctx, orch_res, resolved_child_id, resolved_child_name
                )

            primary_cap = (
                agent_res.execution_plan.steps[0].action
                if agent_res.execution_plan and agent_res.execution_plan.steps
                else self._infer_capability_from_intent(agent_res.intent)
            )
            question = self._format_child_clarification(
                agent_res.missing_information,
                request.user_context.linked_children,
                agent_res.clarification_question or agent_res.final_response,
            )
            conv_ctx.pending_clarification = PendingClarificationContext(
                task_id=agent_res.task_id,
                intent_type=agent_res.intent.intent_type.value if agent_res.intent else "",
                operation=agent_res.intent.operation if agent_res.intent else "",
                capability_id=primary_cap,
                parameters=dict(agent_res.intent.parameters) if agent_res.intent else {},
                missing_information=list(agent_res.missing_information or ["childProfileId"]),
                question=question,
                created_at_utc=datetime.now(timezone.utc).isoformat(),
            )
            res = WorkerTurnResponse(
                request_id=request.request_id,
                task_id=agent_res.task_id,
                task_status=OrchestratorTaskStatus.AWAITING_INFORMATION.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.CLARIFICATION_REQUIRED,
                correlation_id=corr_id,
                requires_information=True,
                missing_information=conv_ctx.pending_clarification.missing_information,
                clarification_question=question,
                final_response=question,
                updated_context=conv_ctx,
            )
            self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
            return res

        # If user said "take me to / go to / open ..." and classifier didn't produce a navigation plan, route to navigation.open_page
        if (
            (not agent_res.execution_plan or all(s.action != "navigation.open_page" for s in agent_res.execution_plan.steps))
            and re.search(r"\b(go\s+to|take\s+me\s+to|navigate\s+(?:me\s+)?to|open\s+(?:that|the\s+[\w\s]*page))\b", request.input_text, re.I)
        ):
            inferred_rk = _normalize_nav_route_key("", request.input_text, request.user_context.user_role)
            if not inferred_rk and conv_ctx.last_route_key:
                inferred_rk = conv_ctx.last_route_key
            if inferred_rk:
                nav_params2: dict[str, Any] = {"routeKey": inferred_rk}
                if resolved_child_id is not None:
                    nav_params2["childProfileId"] = resolved_child_id
                nav_plan2 = ExecutionPlan(
                    task_type="navigation.open_page",
                    steps=[PlanStep(step=1, action="navigation.open_page", description="Open the requested MindCare page.", parameters=nav_params2)],
                )
                orch_res = await self._orchestrator.start_task(
                    plan=nav_plan2,
                    user_context=effective_user_ctx,
                    request_id=request.request_id,
                    conversation_id=conv_id,
                    voice_session_id=request.voice_session_id,
                    task_id=agent_res.task_id,
                )
                return await self._finalize_orchestrator_turn(
                    request, conv_key, conv_id, corr_id, conv_ctx, orch_res, resolved_child_id, resolved_child_name
                )

        # Execute planned capability steps
        if agent_res.execution_plan and agent_res.execution_plan.steps:
            needs_child = any(s.action in _CHILD_SENSITIVE_CAPABILITIES for s in agent_res.execution_plan.steps)
            if (
                request.user_context.user_role == "Parent"
                and needs_child
                and resolved_child_id is None
                and len(request.user_context.linked_children) > 1
            ):
                question = self._format_child_clarification(
                    ["childProfileId"], request.user_context.linked_children, None
                )
                conv_ctx.pending_clarification = PendingClarificationContext(
                    task_id=agent_res.task_id,
                    intent_type=agent_res.intent.intent_type.value if agent_res.intent else "",
                    operation=agent_res.intent.operation if agent_res.intent else "",
                    capability_id=agent_res.execution_plan.steps[0].action,
                    parameters=dict(agent_res.execution_plan.steps[0].parameters or {}),
                    missing_information=["childProfileId"],
                    question=question,
                    created_at_utc=datetime.now(timezone.utc).isoformat(),
                )
                res = WorkerTurnResponse(
                    request_id=request.request_id,
                    task_id=agent_res.task_id,
                    task_status=OrchestratorTaskStatus.AWAITING_INFORMATION.value,
                    handled_by_worker=True,
                    routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                    routing_status=RoutingStatus.CLARIFICATION_REQUIRED,
                    correlation_id=corr_id,
                    requires_information=True,
                    missing_information=["childProfileId"],
                    clarification_question=question,
                    final_response=question,
                    updated_context=conv_ctx,
                )
                self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
                return res

            orch_res = await self._orchestrator.start_task(
                plan=agent_res.execution_plan,
                user_context=effective_user_ctx,
                request_id=request.request_id,
                conversation_id=conv_id,
                voice_session_id=request.voice_session_id,
                task_id=agent_res.task_id,
            )
            return await self._finalize_orchestrator_turn(
                request, conv_key, conv_id, corr_id, conv_ctx, orch_res, resolved_child_id, resolved_child_name
            )

        # Fallback for explicit navigation requests that IntentClassifier treated as conversation
        if re.search(r"\b(go\s+to|take\s+me\s+to|navigate\s+(?:me\s+)?to|open\s+(?:the\s+)?[\w\s]*page)\b", request.input_text, re.I):
            inferred_rk = _normalize_nav_route_key("", request.input_text, request.user_context.user_role)
            if inferred_rk:
                nav_params: dict[str, Any] = {"routeKey": inferred_rk}
                if resolved_child_id is not None:
                    nav_params["childProfileId"] = resolved_child_id
                nav_plan = ExecutionPlan(
                    task_type="navigation.open_page",
                    steps=[
                        PlanStep(
                            step=1,
                            action="navigation.open_page",
                            description="Open the requested MindCare page.",
                            parameters=nav_params,
                        )
                    ],
                )
                orch_res = await self._orchestrator.start_task(
                    plan=nav_plan,
                    user_context=effective_user_ctx,
                    request_id=request.request_id,
                    conversation_id=conv_id,
                    voice_session_id=request.voice_session_id,
                    task_id=agent_res.task_id,
                )
                return await self._finalize_orchestrator_turn(
                    request, conv_key, conv_id, corr_id, conv_ctx, orch_res, resolved_child_id, resolved_child_name
                )

        # Follow-up question grounded in last retrieved structured evidence
        if _is_report_followup_question(request.input_text, agent_res.intent, conv_ctx) and conv_ctx.last_report is not None:
            rep = conv_ctx.last_report
            # Re-verify ownership if parent switched children or report belongs to another child
            if request.user_context.user_role == "Parent" and request.user_context.authorized_child_ids:
                if rep.child_profile_id and rep.child_profile_id not in request.user_context.authorized_child_ids:
                    res = WorkerTurnResponse(
                        request_id=request.request_id,
                        task_id=agent_res.task_id,
                        task_status=OrchestratorTaskStatus.FAILED.value,
                        handled_by_worker=True,
                        routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                        routing_status=RoutingStatus.EXECUTION_FAILED,
                        correlation_id=corr_id,
                        errors=["UNAUTHORIZED"],
                        final_response="You are not authorized to view that child's report.",
                        updated_context=conv_ctx,
                    )
                    self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
                    return res

            records = [build_evidence_from_last_report(conv_id, rep, conv_ctx.active_child_name)]
            grounded_reply, _ = await self._evidence_generator.generate(
                question=request.input_text,
                records=records,
                user_role=request.user_context.user_role,
                recent_history=conv_ctx.recent_history,
            )
            res = WorkerTurnResponse(
                request_id=request.request_id,
                task_id=agent_res.task_id,
                task_status=OrchestratorTaskStatus.COMPLETED.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.EXECUTED,
                correlation_id=corr_id,
                evidence_used=records,
                final_response=grounded_reply,
                updated_context=conv_ctx,
            )
            self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
            return res

        # If text clearly asked for application data/actions without a plan, fail explicitly instead of legacy fallback
        if _is_application_specific_text(request.input_text, conv_ctx):
            res = WorkerTurnResponse(
                request_id=request.request_id,
                task_id=agent_res.task_id,
                task_status=OrchestratorTaskStatus.FAILED.value,
                handled_by_worker=True,
                routing_category=RoutingCategory.APPLICATION_SPECIFIC,
                routing_status=RoutingStatus.EXECUTION_FAILED,
                correlation_id=corr_id,
                errors=agent_res.errors or ["CAPABILITY_PLAN_UNAVAILABLE"],
                final_response=(
                    "I couldn't find or run the right MindCare data capability for that request right now. "
                    "Please clarify which report, child, or page you want to check."
                ),
                updated_context=conv_ctx,
            )
            self._log_turn_diagnostics(corr_id, conv_id, request, conv_ctx, res)
            return res

        return WorkerTurnResponse(
            request_id=request.request_id,
            task_id=agent_res.task_id,
            task_status=OrchestratorTaskStatus.COMPLETED.value,
            handled_by_worker=False,
            routing_category=RoutingCategory.ORDINARY_CONVERSATION,
            routing_status=RoutingStatus.ORDINARY_CHAT,
            correlation_id=corr_id,
            final_response=agent_res.final_response,
            errors=agent_res.errors,
            updated_context=conv_ctx,
        )

    async def resume_information(
        self,
        task_id: str,
        user_context: AuthenticatedUserContext,
        provided_params: dict[str, Any],
    ) -> WorkerTurnResponse:
        orch_res = await self._orchestrator.resume_with_information(task_id, user_context, provided_params)
        return self._from_orchestrator(orch_res)

    async def resume_approval(
        self,
        task_id: str,
        user_context: AuthenticatedUserContext,
        decision: ApprovalDecision,
    ) -> WorkerTurnResponse:
        orch_res = await self._orchestrator.resume_with_approval(task_id, user_context, decision)
        return self._from_orchestrator(orch_res)

    async def cancel_task(
        self,
        task_id: str,
        user_context: AuthenticatedUserContext,
    ) -> WorkerTurnResponse:
        orch_res = await self._orchestrator.cancel_task(task_id, user_context)
        return self._from_orchestrator(orch_res)

    @staticmethod
    def _infer_capability_from_intent(intent: Any) -> str | None:
        if intent is None:
            return None
        from apps.agent.worker.planner import _INTENT_TO_CAPABILITIES
        cands = _INTENT_TO_CAPABILITIES.get((intent.intent_type, intent.operation), [])
        return cands[0] if cands else None

    @staticmethod
    def _format_child_clarification(
        missing: list[str],
        linked: list[LinkedChildContext],
        default_question: str | None,
    ) -> str:
        if linked and (not missing or any(m in ("childProfileId", "childName", "child") for m in missing)):
            names = ", ".join(c.child_name for c in linked)
            return f"Which child would you like me to look up ({names})?"
        return default_question or "Which child would you like me to look up?"

    @staticmethod
    def _answer_from_last_report(input_text: str, conv_ctx: ConversationContextModel) -> str | None:
        report = conv_ctx.last_report
        if report is None:
            return None
        record = build_evidence_from_last_report(conv_ctx.conversation_id, report, conv_ctx.active_child_name)
        return deterministic_evidence_response(input_text, [record])

    def _record_turn_context(
        self,
        conv_key: str,
        ctx: ConversationContextModel,
        res: TaskExecutionResult,
        resolved_child_id: int | None,
        resolved_child_name: str | None,
    ) -> None:
        if resolved_child_id is not None:
            ctx.active_child_profile_id = resolved_child_id
        if resolved_child_name:
            ctx.active_child_name = resolved_child_name
        ctx.pending_clarification = None

        for step_res in res.step_results.values():
            if not step_res.success:
                continue
            ctx.last_capability_id = step_res.capability_id
            data = step_res.result_data if isinstance(step_res.result_data, dict) else {}
            rk = data.get("routeKey") or _CAPABILITY_TO_ROUTE_KEY.get(step_res.capability_id)
            if isinstance(rk, str) and rk:
                ctx.last_route_key = rk
            if step_res.capability_id in (
                "insights.get_weekly",
                "insights.get_daily_summary",
                "reports.get_latest",
                "assessment.get_history",
                "mood.get_trends",
            ):
                cid = data.get("childProfileId") or ctx.active_child_profile_id or 0
                cname = data.get("childName") or ctx.active_child_name or ""
                if isinstance(cid, int) and cid > 0:
                    ctx.active_child_profile_id = cid
                if isinstance(cname, str) and cname:
                    ctx.active_child_name = cname
                rep_id = data.get("reportId") if isinstance(data.get("reportId"), int) else None
                ctx.last_report = LastReportContext(
                    resource_type=step_res.capability_id,
                    report_id=rep_id,
                    child_profile_id=int(cid) if isinstance(cid, int) else 0,
                    child_name=str(cname),
                    result_state=str(data.get("resultState") or "Success"),
                    source=str(data.get("source") or "") or None,
                    period_start=str(data.get("periodStart") or data.get("weekStartDate") or data.get("reportDate") or "") or None,
                    period_end=str(data.get("periodEnd") or data.get("weekEndDate") or "") or None,
                    route_key=str(rk) if rk else None,
                    summary=step_res.summary or str(data.get("summary") or ""),
                    data=dict(data),
                    retrieved_at_utc=str(data.get("retrievedAtUtc") or "") or None,
                )

        self._conv_context[conv_key] = ctx

    @staticmethod
    def _log_turn_diagnostics(
        corr_id: str,
        conv_id: str,
        request: MainAgentRequest,
        conv_ctx: ConversationContextModel,
        response: WorkerTurnResponse,
    ) -> None:
        caps = ",".join(e.capability_id for e in response.evidence_used) or "none"
        states = ",".join(e.result_state for e in response.evidence_used) or "none"
        logger.info(
            "worker_turn correlation_id=%s request_id=%s conversation_id=%s source=%s role=%s "
            "child_profile_id=%s routing_category=%s routing_status=%s task_status=%s "
            "capabilities=%s result_states=%s navigation_route=%s",
            corr_id,
            request.request_id,
            conv_id,
            request.input_source,
            request.user_context.user_role,
            conv_ctx.active_child_profile_id,
            response.routing_category.value,
            response.routing_status.value,
            response.task_status,
            caps,
            states,
            response.navigation_route,
        )

    @staticmethod
    def _from_orchestrator(
        res: TaskExecutionResult,
        conv_ctx: ConversationContextModel | None = None,
    ) -> WorkerTurnResponse:
        nav_route: str | None = None
        summaries: list[str] = []
        for step_res in res.step_results.values():
            if step_res.success and step_res.summary:
                summaries.append(step_res.summary)
            if step_res.success and isinstance(step_res.result_data, dict):
                route = step_res.result_data.get("route")
                if isinstance(route, str) and _is_approved_nav_route(route):
                    nav_route = route

        final_text = res.final_response
        if res.task_status == OrchestratorTaskStatus.COMPLETED and summaries:
            final_text = " ".join(summaries)

        routing_status = (
            RoutingStatus.AWAITING_INFORMATION if False else
            RoutingStatus.CLARIFICATION_REQUIRED if res.task_status == OrchestratorTaskStatus.AWAITING_INFORMATION else
            RoutingStatus.APPROVAL_REQUIRED if res.task_status == OrchestratorTaskStatus.AWAITING_APPROVAL else
            RoutingStatus.EXECUTION_FAILED if res.task_status == OrchestratorTaskStatus.FAILED else
            RoutingStatus.EXECUTED
        )

        return WorkerTurnResponse(
            request_id=res.request_id,
            task_id=res.task_id,
            task_status=res.task_status.value,
            handled_by_worker=True,
            routing_category=RoutingCategory.APPLICATION_SPECIFIC,
            routing_status=routing_status,
            requires_information=res.task_status == OrchestratorTaskStatus.AWAITING_INFORMATION,
            missing_information=res.missing_information,
            clarification_question=res.final_response if res.task_status == OrchestratorTaskStatus.AWAITING_INFORMATION else None,
            requires_approval=res.task_status == OrchestratorTaskStatus.AWAITING_APPROVAL,
            approval_request=res.approval_request,
            progress_events=res.progress_events,
            step_results=res.step_results,
            navigation_route=nav_route,
            final_response=final_text,
            errors=res.errors,
            updated_context=conv_ctx,
        )
