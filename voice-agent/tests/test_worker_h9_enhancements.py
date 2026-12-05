"""Tests for Child Buddy emotional depth, guided workflows, Parent Buddy action plans/comparisons, and Memory/Voice UX."""

from typing import Any

import pytest

from apps.agent import mindcare_prompts
from apps.agent.emotion.emotion_evidence import evaluate_verbal
from apps.agent.emotion.emotion_models import EmotionCueObservation
from apps.agent.emotion.response_adapter import adapt_response_guidance
from apps.agent.language import Language
from apps.agent.mindcare_assistant import MindCareAssistant
from apps.agent.mindcare_intelligence import MindCareVoiceIntelligence
from apps.agent.worker.agent import MainAIAgent
from apps.agent.worker.capability_client import CapabilityClient
from apps.agent.worker.capability_executor import CapabilityExecutor
from apps.agent.worker.intent_classifier import IntentClassifier
from apps.agent.worker.orchestrator_schemas import CapabilityExecutionResult, OrchestratorTaskStatus
from apps.agent.worker.runtime import WorkerRuntimeService
from apps.agent.worker.schemas import (
    AuthenticatedUserContext,
    CapabilitySpec,
    IntentResult,
    IntentType,
    LinkedChildContext,
    MainAgentRequest,
)
from apps.agent.worker.workflow_persistence import InMemoryWorkflowStateStore
from packages.core.config import Settings


class _StubCapClient(CapabilityClient):
    def __init__(self, specs: list[CapabilitySpec]) -> None:
        self._specs = specs

    async def discover_capabilities(
        self,
        user_context: AuthenticatedUserContext,
        intent: IntentResult,
        page_context: dict[str, Any] | None = None,
    ) -> list[CapabilitySpec]:
        return [s for s in self._specs if user_context.user_role in s.allowed_roles]


class _EnhancementsClassifier(IntentClassifier):
    async def classify(
        self,
        input_text: str,
        user_role: str,
        current_route: str | None = None,
        page_context: dict[str, Any] | None = None,
    ) -> IntentResult:
        low = input_text.lower()
        if "journal" in low:
            return IntentResult(intent_type=IntentType.JOURNAL, operation="guided_entry", is_action_oriented=True)
        if "check-in" in low or "assessment" in low:
            return IntentResult(intent_type=IntentType.ASSESSMENT, operation="guided_checkin", is_action_oriented=True)
        if "compare" in low:
            return IntentResult(intent_type=IntentType.INSIGHTS, operation="compare_weekly", is_action_oriented=True)
        if "action plan" in low or "walk plan" in low:
            return IntentResult(
                intent_type=IntentType.PARENT_DASHBOARD,
                operation="create_action_plan",
                parameters={"title": "10-minute evening walk", "childName": "Shreyansh"},
                is_action_oriented=True,
            )
        if "remember" in low:
            return IntentResult(intent_type=IntentType.PROFILE, operation="list_memories", is_action_oriented=True)
        if "forget" in low:
            return IntentResult(
                intent_type=IntentType.PROFILE,
                operation="delete_memory",
                parameters={"query": "cricket"},
                is_action_oriented=True,
            )
        return IntentResult(intent_type=IntentType.CONVERSATION, is_action_oriented=False)


class _EnhancementsExecutor(CapabilityExecutor):
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(
        self,
        capability_id: str,
        parameters: dict[str, Any],
        execution_context: dict[str, Any],
    ) -> CapabilityExecutionResult:
        self.calls.append((capability_id, dict(parameters)))
        if capability_id == "assessment.start":
            qs = [{"questionId": i, "text": f"Question {i}?", "category": "Mood"} for i in range(1, 11)]
            return CapabilityExecutionResult(
                execution_id="ex-as",
                capability_id=capability_id,
                success=True,
                summary="Questions loaded.",
                result_data={"questions": qs},
            )
        if capability_id == "insights.get_weekly":
            return CapabilityExecutionResult(
                execution_id="ex-wk",
                capability_id=capability_id,
                success=True,
                summary="Weekly insights with comparison.",
                result_data={"childProfileId": 1, "childName": "Shreyansh", "comparePrevious": parameters.get("comparePrevious")},
            )
        return CapabilityExecutionResult(
            execution_id="ex-ok",
            capability_id=capability_id,
            success=True,
            summary=f"Executed {capability_id}",
            result_data=dict(parameters),
        )


def _all_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(capability_id="journal.draft", name="Draft", allowed_roles=["Child"]),
        CapabilitySpec(capability_id="journal.submit", name="Submit", allowed_roles=["Child"], requires_confirmation=True),
        CapabilitySpec(capability_id="assessment.start", name="Start", allowed_roles=["Child"]),
        CapabilitySpec(capability_id="assessment.submit", name="Submit", allowed_roles=["Child"], requires_confirmation=True),
        CapabilitySpec(capability_id="insights.get_weekly", name="Weekly", allowed_roles=["Parent"]),
        CapabilitySpec(capability_id="action_plan.create", name="Plan", allowed_roles=["Parent"], requires_confirmation=True),
        CapabilitySpec(capability_id="memory.list", name="MemList", allowed_roles=["Child", "Parent"]),
        CapabilitySpec(capability_id="memory.delete", name="MemDel", allowed_roles=["Child", "Parent"], requires_confirmation=True),
    ]


def test_hinglish_idioms_mood_arc_and_age_pacing() -> None:
    assert evaluate_verbal("Yaar aaj dimag kharab ho raha hai", "hinglish").state == "frustration"
    assert evaluate_verbal("Mann nahi lag raha aaj", "hinglish").state == "sadness"
    assert evaluate_verbal("Haan haan sab badhiya hai", "hinglish").sarcastic_candidate is True

    # Mood arc continuity when current turn is neutral
    past_sad = EmotionCueObservation(
        possible_state="sadness", confidence=0.65, analysis_quality="usable", session_id="s1"
    )
    guidance = adapt_response_guidance(None, session_id="s1", emotion_history=[past_sad])
    assert "unhurried" in guidance.lower()

    # Age-adapted phrasing
    young = mindcare_prompts.turn_context("child_buddy", Language.ENGLISH, None, age=8)
    teen = mindcare_prompts.turn_context("child_buddy", Language.ENGLISH, None, age=15)
    assert "young child" in young.lower()
    assert "teenager" in teen.lower()


@pytest.mark.asyncio
async def test_emotion_cue_proactive_breathing_and_approval_sync() -> None:
    intel = MindCareVoiceIntelligence(analyze=None, api_client=None, session_id="vs-emo", mode="child_buddy")
    intel.latest_emotion_cue = EmotionCueObservation(
        possible_state="nervousness",
        confidence=0.70,
        uncertainty="moderate",
        analysis_quality="usable",
        session_id="vs-emo",
    )

    approvals: list[dict] = []
    specs = _all_specs()
    runtime = WorkerRuntimeService(
        capability_client=_StubCapClient(specs),
        executor=_EnhancementsExecutor(),
        state_store=InMemoryWorkflowStateStore(),
        main_agent=MainAIAgent(classifier=_EnhancementsClassifier(), capability_client=_StubCapClient(specs)),
    )
    assistant = MindCareAssistant(
        settings=Settings(),
        mode="child_buddy",
        user_id="child-1",
        session_id="vs-emo",
        child_profile_id=1,
        intelligence=intel,
        worker_runtime=runtime,
        on_approval_request=lambda req: approvals.append(req),
    )

    # Inferred emotion cues alone must not trigger an activity offer.
    d1 = await assistant.evaluate_capability("hmm okay")
    assert d1.requires_capability is False

    # An explicit request for a grounding activity may offer one.
    d1 = await assistant.evaluate_capability("Could you suggest a grounding activity?")
    assert d1.requires_capability is True
    assert "grounding" in (d1.conversational_reply or "").lower()

    # Approval-required action publishes to on_approval_request
    d2 = await assistant.evaluate_capability("Forget cricket")
    assert d2.requires_capability is True
    assert len(approvals) == 1
    assert approvals[0]["capability_id"] == "memory.delete"


@pytest.mark.asyncio
async def test_guided_journal_and_guided_assessment_flows() -> None:
    specs = _all_specs()
    ex = _EnhancementsExecutor()
    runtime = WorkerRuntimeService(
        capability_client=_StubCapClient(specs),
        executor=ex,
        state_store=InMemoryWorkflowStateStore(),
        main_agent=MainAIAgent(classifier=_EnhancementsClassifier(), capability_client=_StubCapClient(specs)),
    )
    child_ctx = AuthenticatedUserContext(user_id="c1", user_role="Child", child_profile_id=1)

    # Guided journal: 3 questions -> journal.draft + journal.submit (requires approval)
    r1 = await runtime.handle_turn(MainAgentRequest(request_id="j1", input_text="Help me write my journal", input_source="chat", conversation_id="c-j", user_context=child_ctx))
    assert r1.requires_information is True
    r2 = await runtime.handle_turn(MainAgentRequest(request_id="j2", input_text="Played football", input_source="chat", conversation_id="c-j", user_context=child_ctx.model_copy(update={"conversation_context": r1.updated_context})))
    assert r2.requires_information is True
    r3 = await runtime.handle_turn(MainAgentRequest(request_id="j3", input_text="Math was hard", input_source="chat", conversation_id="c-j", user_context=child_ctx.model_copy(update={"conversation_context": r2.updated_context})))
    assert r3.requires_information is True
    r4 = await runtime.handle_turn(MainAgentRequest(request_id="j4", input_text="Overall felt good", input_source="chat", conversation_id="c-j", user_context=child_ctx.model_copy(update={"conversation_context": r3.updated_context})))
    assert r4.task_status == OrchestratorTaskStatus.AWAITING_APPROVAL.value
    assert r4.approval_request is not None
    assert r4.approval_request.capability_id == "journal.submit"

    # Guided 10-question assessment -> assessment.submit (requires approval)
    a_res = await runtime.handle_turn(MainAgentRequest(request_id="a0", input_text="Ask me the check-in questions", input_source="voice", conversation_id="c-a", user_context=child_ctx))
    assert "Question 1 of 10" in a_res.final_response
    cur_ctx = a_res.updated_context
    for idx in range(10):
        a_res = await runtime.handle_turn(
            MainAgentRequest(
                request_id=f"a-{idx+1}",
                input_text="Sometimes",
                input_source="voice",
                conversation_id="c-a",
                user_context=child_ctx.model_copy(update={"conversation_context": cur_ctx}),
            )
        )
        cur_ctx = a_res.updated_context
    assert a_res.task_status == OrchestratorTaskStatus.AWAITING_APPROVAL.value
    assert a_res.approval_request is not None
    assert a_res.approval_request.capability_id == "assessment.submit"


@pytest.mark.asyncio
async def test_parent_action_plan_week_comparison_and_memory_list() -> None:
    specs = _all_specs()
    ex = _EnhancementsExecutor()
    runtime = WorkerRuntimeService(
        capability_client=_StubCapClient(specs),
        executor=ex,
        state_store=InMemoryWorkflowStateStore(),
        main_agent=MainAIAgent(classifier=_EnhancementsClassifier(), capability_client=_StubCapClient(specs)),
    )
    parent_ctx = AuthenticatedUserContext(
        user_id="p1",
        user_role="Parent",
        authorized_child_ids=[1],
        linked_children=[LinkedChildContext(child_profile_id=1, child_name="Shreyansh")],
    )

    c_res = await runtime.handle_turn(MainAgentRequest(request_id="w1", input_text="How does this week compare to last week?", input_source="chat", conversation_id="p-c", user_context=parent_ctx))
    assert c_res.handled_by_worker is True
    assert ex.calls[-1][1].get("comparePrevious") is True

    p_res = await runtime.handle_turn(MainAgentRequest(request_id="p1", input_text="Create a 10-minute evening walk plan for Shreyansh", input_source="chat", conversation_id="p-c", user_context=parent_ctx))
    assert p_res.requires_approval is True
    assert p_res.approval_request is not None
    assert p_res.approval_request.capability_id == "action_plan.create"

    m_res = await runtime.handle_turn(MainAgentRequest(request_id="m1", input_text="What do you remember about me?", input_source="chat", conversation_id="p-c", user_context=parent_ctx))
    assert m_res.handled_by_worker is True
    assert ex.calls[-1][0] == "memory.list"


@pytest.mark.asyncio
async def test_capabilities_help_for_parent_and_child() -> None:
    specs = _all_specs()
    runtime = WorkerRuntimeService(
        capability_client=_StubCapClient(specs),
        executor=_EnhancementsExecutor(),
        state_store=InMemoryWorkflowStateStore(),
        main_agent=MainAIAgent(classifier=_EnhancementsClassifier(), capability_client=_StubCapClient(specs)),
    )
    parent_ctx = AuthenticatedUserContext(user_id="p1", user_role="Parent", authorized_child_ids=[1])
    child_ctx = AuthenticatedUserContext(user_id="c1", user_role="Child", child_profile_id=1)

    p_help = await runtime.handle_turn(MainAgentRequest(request_id="h1", input_text="What can you do?", input_source="chat", conversation_id="p-h", user_context=parent_ctx))
    assert p_help.handled_by_worker is True
    assert "Nidhi" in p_help.final_response
    assert "action plans" in p_help.final_response.lower()

    c_help = await runtime.handle_turn(MainAgentRequest(request_id="h2", input_text="What are your capabilities?", input_source="voice", conversation_id="c-h", user_context=child_ctx))
    assert c_help.handled_by_worker is True
    assert "journal" in c_help.final_response.lower()
    assert "breathing" in c_help.final_response.lower()
    assert c_help.updated_context is not None
    assert c_help.updated_context.last_route_key == "demo"


@pytest.mark.asyncio
async def test_child_daily_insights_nav_demo_followup_and_tone_guidance() -> None:
    specs = _all_specs() + [
        CapabilitySpec(capability_id="navigation.open_page", name="Nav", allowed_roles=["Child", "Parent"], required_parameters=["routeKey"]),
    ]

    class _NavAndJournalClassifier(IntentClassifier):
        async def classify(self, input_text: str, user_role: str, current_route: str | None = None, page_context: dict[str, Any] | None = None) -> IntentResult:
            low = input_text.lower()
            if "yes, save" in low:
                return IntentResult(
                    intent_type=IntentType.JOURNAL,
                    operation="save_entry",
                    missing_information=["bestPart", "difficultPart", "dayDescription"],
                    requires_clarification=True,
                    is_action_oriented=True,
                )
            if "open that" in low:
                return IntentResult(
                    intent_type=IntentType.NAVIGATION,
                    operation="open_page",
                    parameters={"routeKey": "that"},
                    is_action_oriented=True,
                )
            return IntentResult(intent_type=IntentType.CONVERSATION, is_action_oriented=False)

    class _NavExec(_EnhancementsExecutor):
        async def execute(self, capability_id: str, parameters: dict[str, Any], execution_context: dict[str, Any]) -> CapabilityExecutionResult:
            if capability_id == "navigation.open_page":
                rk = parameters.get("routeKey")
                route_map = {"child_daily_insights": "/Child/DailyInsights", "demo": "/Home/Demo"}
                return CapabilityExecutionResult(
                    execution_id="ex-nav",
                    capability_id=capability_id,
                    success=True,
                    summary=f"Opening {rk}.",
                    result_data={"route": route_map.get(str(rk), "/Child/Index"), "page": rk},
                )
            return await super().execute(capability_id, parameters, execution_context)

    runtime = WorkerRuntimeService(
        capability_client=_StubCapClient(specs),
        executor=_NavExec(),
        state_store=InMemoryWorkflowStateStore(),
        main_agent=MainAIAgent(classifier=_NavAndJournalClassifier(), capability_client=_StubCapClient(specs)),
    )
    child_ctx = AuthenticatedUserContext(user_id="c1", user_role="Child", child_profile_id=1)

    # 1. Child "take me to my daily insights page" -> /Child/DailyInsights
    r_daily = await runtime.handle_turn(MainAgentRequest(request_id="d1", input_text="Okay, take me to my daily insights page.", input_source="voice", conversation_id="c-nav", user_context=child_ctx))
    assert r_daily.navigation_route == "/Child/DailyInsights"

    # 2. "What can you do?" -> "Ah yes, open that." -> /Home/Demo
    r_help = await runtime.handle_turn(MainAgentRequest(request_id="d2", input_text="What can you do?", input_source="voice", conversation_id="c-demo", user_context=child_ctx))
    r_open = await runtime.handle_turn(MainAgentRequest(request_id="d3", input_text="Ah yes, open that.", input_source="voice", conversation_id="c-demo", user_context=child_ctx.model_copy(update={"conversation_context": r_help.updated_context})))
    assert r_open.navigation_route == "/Home/Demo"

    # 3. "Yes, save it." reuses pending_journal_draft without re-asking for bestPart/difficultPart/dayDescription
    from apps.agent.worker.schemas import ConversationContextModel
    draft_ctx = ConversationContextModel(
        conversation_id="c-j",
        pending_journal_draft={"bestPart": "Finished project", "difficultPart": "Worry about marks", "dayDescription": "Mid"},
    )
    r_save = await runtime.handle_turn(MainAgentRequest(request_id="d4", input_text="Yes, save it.", input_source="voice", conversation_id="c-j", user_context=child_ctx.model_copy(update={"conversation_context": draft_ctx})))
    assert r_save.requires_information is False
    assert r_save.requires_approval is True
    assert r_save.approval_request is not None
    assert r_save.approval_request.capability_id == "journal.submit"

    # 4. Private tone guidance never exposes model labels or confidence values
    intel = MindCareVoiceIntelligence(analyze=None, api_client=None, session_id="vs-g", mode="child_buddy")
    intel.latest_emotion_cue = EmotionCueObservation(
        possible_state="uncertain", possible_sarcasm=True, confidence=0.38, analysis_quality="limited", session_id="vs-g"
    )
    assert "positive phrasing" in intel.guidance().lower()
    assert "confidence" not in intel.guidance().lower()
    assert "uncertain" not in intel.guidance().lower()
