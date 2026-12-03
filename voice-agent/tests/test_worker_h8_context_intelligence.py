"""H8 regression tests for MindCare Context Intelligence & Parent Buddy Awareness (Tests A-L)."""

from typing import Any

import pytest

from apps.agent.mindcare_assistant import MindCareAssistant
from apps.agent.worker.agent import MainAIAgent
from apps.agent.worker.capability_client import CapabilityClient
from apps.agent.worker.capability_executor import CapabilityExecutor
from apps.agent.worker.intent_classifier import IntentClassifier
from apps.agent.worker.orchestrator_schemas import CapabilityExecutionResult
from apps.agent.worker.runtime import WorkerRuntimeService
from apps.agent.worker.schemas import (
    AuthenticatedUserContext,
    CapabilitySpec,
    ConversationContextModel,
    IntentResult,
    IntentType,
    LinkedChildContext,
    MainAgentRequest,
)
from apps.agent.worker.workflow_persistence import InMemoryWorkflowStateStore
from packages.core.config import Settings


class _H8CapabilityClient(CapabilityClient):
    def __init__(self, specs: list[CapabilitySpec]) -> None:
        self._specs = specs

    async def discover_capabilities(
        self,
        user_context: AuthenticatedUserContext,
        intent: IntentResult,
        page_context: dict[str, Any] | None = None,
    ) -> list[CapabilitySpec]:
        return [s for s in self._specs if user_context.user_role in s.allowed_roles]


class _H8IntentClassifier(IntentClassifier):
    async def classify(
        self,
        input_text: str,
        user_role: str,
        current_route: str | None = None,
        page_context: dict[str, Any] | None = None,
    ) -> IntentResult:
        low = input_text.lower()
        if "weekly" in low and not ("navigate" in low or "open" in low or "take me" in low):
            # Simulate realistic LLM omitting childProfileId and sometimes even childName
            return IntentResult(
                intent_type=IntentType.INSIGHTS,
                operation="get_weekly",
                target="weekly_insights",
                parameters={},
                missing_information=["childProfileId"],
                requires_clarification=True,
                is_action_oriented=True,
            )
        if "assessment" in low:
            return IntentResult(
                intent_type=IntentType.ASSESSMENT,
                operation="get_history",
                target="assessment",
                parameters={},
                is_action_oriented=True,
            )
        if "navigate" in low or "take me" in low or "open" in low:
            if "weekly" in low:
                rk = "parent_weekly_insights"
            elif "that" in low or "report" in low:
                rk = "that_page"
            else:
                rk = "parent_dashboard"
            return IntentResult(
                intent_type=IntentType.NAVIGATION,
                operation="open_page",
                target="navigation",
                parameters={"routeKey": rk},
                is_action_oriented=True,
            )
        return IntentResult(intent_type=IntentType.CONVERSATION, is_action_oriented=False)


class _H8ActionExecutor(CapabilityExecutor):
    def __init__(self, missing_report_for_child_id: int | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._missing_child = missing_report_for_child_id

    async def execute(
        self,
        capability_id: str,
        parameters: dict[str, Any],
        execution_context: dict[str, Any],
    ) -> CapabilityExecutionResult:
        self.calls.append({"capability_id": capability_id, "parameters": parameters, "ctx": execution_context})
        cid = parameters.get("childProfileId") or execution_context.get("child_profile_id")
        cname = "Shreyansh" if cid == 1 else "Ananya" if cid == 2 else f"Child-{cid}"

        if capability_id == "insights.get_weekly":
            if self._missing_child is not None and cid == self._missing_child:
                return CapabilityExecutionResult(
                    execution_id="exec-w-empty",
                    capability_id=capability_id,
                    success=True,
                    summary=f"I couldn't find a generated weekly report with wellbeing data for {cname} yet.",
                    result_data={
                        "resultState": "NoData",
                        "childProfileId": cid,
                        "childName": cname,
                        "hasData": False,
                        "routeKey": "parent_weekly_insights",
                    },
                )
            return CapabilityExecutionResult(
                execution_id=f"exec-w-{cid}",
                capability_id=capability_id,
                success=True,
                summary=f"I've retrieved {cname}'s weekly insights: mostly Calm with 4 mood check-ins.",
                result_data={
                    "resultState": "Success",
                    "childProfileId": cid,
                    "childName": cname,
                    "weekStartDate": "2026-11-23",
                    "weekEndDate": "2026-11-29",
                    "hasData": True,
                    "mostCommonMood": "Calm",
                    "moodCounts": {"Calm": 3, "Happy": 1},
                    "summary": "Mostly Calm with 4 mood check-ins.",
                    "routeKey": "parent_weekly_insights",
                    "retrievedAtUtc": "2026-12-01T07:00:00Z",
                },
            )
        if capability_id == "assessment.get_history":
            return CapabilityExecutionResult(
                execution_id=f"exec-a-{cid}",
                capability_id=capability_id,
                success=True,
                summary=f"{cname} has 2 completed wellbeing assessment(s).",
                result_data={
                    "resultState": "Success",
                    "childProfileId": cid,
                    "childName": cname,
                    "totalCount": 2,
                    "routeKey": "parent_assessment_history",
                },
            )
        if capability_id == "navigation.open_page":
            rk = parameters.get("routeKey", "parent_dashboard")
            route_map = {
                "parent_dashboard": "/Parent/Index",
                "parent_weekly_insights": f"/Parent/WeeklyInsights?childId={cid}" if cid else "/Parent/WeeklyInsights",
                "parent_assessment_history": f"/Parent/History?childId={cid}" if cid else "/Parent/History",
            }
            return CapabilityExecutionResult(
                execution_id=f"exec-n-{cid}",
                capability_id=capability_id,
                success=True,
                summary=f"Opening {rk.replace('_', ' ')} for you.",
                result_data={"route": route_map.get(rk, "/Parent/Index"), "page": rk, "childProfileId": cid},
            )
        return CapabilityExecutionResult(execution_id="exec-0", capability_id=capability_id, success=False)


def _specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(capability_id="insights.get_weekly", name="Weekly", allowed_roles=["Parent"]),
        CapabilitySpec(capability_id="assessment.get_history", name="Assessment", allowed_roles=["Child", "Parent"]),
        CapabilitySpec(capability_id="navigation.open_page", name="Nav", allowed_roles=["Child", "Parent"], required_parameters=["routeKey"]),
    ]


def _make_runtime(executor: _H8ActionExecutor | None = None) -> tuple[WorkerRuntimeService, _H8ActionExecutor]:
    ex = executor or _H8ActionExecutor()
    runtime = WorkerRuntimeService(
        capability_client=_H8CapabilityClient(_specs()),
        executor=ex,
        state_store=InMemoryWorkflowStateStore(),
        main_agent=MainAIAgent(classifier=_H8IntentClassifier(), capability_client=_H8CapabilityClient(_specs())),
    )
    return runtime, ex


def _parent_ctx(active_child_id: int | None = None, conv_ctx: ConversationContextModel | None = None) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id="parent-1",
        user_role="Parent",
        child_profile_id=active_child_id,
        authorized_child_ids=[1, 2],
        linked_children=[
            LinkedChildContext(child_profile_id=1, child_name="Shreyansh"),
            LinkedChildContext(child_profile_id=2, child_name="Ananya"),
        ],
        conversation_context=conv_ctx,
    )


@pytest.mark.asyncio
async def test_h8_a_child_resolution_from_utterance() -> None:
    """Test A: 'Fetch weekly insights of Shreyansh.' resolves child automatically without clarification."""
    runtime, ex = _make_runtime()
    res = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-a",
            input_text="Fetch weekly insights of Shreyansh.",
            input_source="voice",
            conversation_id="pconv-1",
            user_context=_parent_ctx(),
        )
    )
    assert res.handled_by_worker is True
    assert res.requires_information is False
    assert "Shreyansh" in res.final_response
    assert "Calm" in res.final_response
    assert ex.calls[0]["parameters"]["childProfileId"] == 1
    assert res.updated_context is not None
    assert res.updated_context.active_child_profile_id == 1


@pytest.mark.asyncio
async def test_h8_b_clarification_continuation_resumes_weekly_insights() -> None:
    """Test B: 'Show weekly insights.' -> asks which child -> 'Shreyansh.' -> resumes and retrieves report."""
    runtime, ex = _make_runtime()
    res1 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-b1",
            input_text="Show weekly insights.",
            input_source="voice",
            conversation_id="pconv-b",
            user_context=_parent_ctx(),
        )
    )
    assert res1.requires_information is True
    assert res1.updated_context is not None
    assert res1.updated_context.pending_clarification is not None

    # Simulate next turn (even after process restart by passing durable updated_context)
    res2 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-b2",
            input_text="Shreyansh.",
            input_source="voice",
            conversation_id="pconv-b",
            user_context=_parent_ctx(conv_ctx=res1.updated_context),
        )
    )
    assert res2.handled_by_worker is True
    assert res2.requires_information is False
    assert "Shreyansh" in res2.final_response
    assert ex.calls[0]["capability_id"] == "insights.get_weekly"
    assert ex.calls[0]["parameters"]["childProfileId"] == 1


@pytest.mark.asyncio
async def test_h8_c_d_e_f_report_grounding_followup_and_navigation() -> None:
    """Tests C, D, E, F: Grounded mood follow-up, assessment history with active child, and 'open that report'."""
    runtime, ex = _make_runtime()
    r1 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-1",
            input_text="Fetch weekly insights of Shreyansh.",
            input_source="chat",
            conversation_id="pconv-cdef",
            user_context=_parent_ctx(),
        )
    )
    assert "Calm" in r1.final_response

    # Test C: Follow-up grounded in retrieved report
    r2 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-2",
            input_text="What was his most common mood?",
            input_source="chat",
            conversation_id="pconv-cdef",
            user_context=_parent_ctx(conv_ctx=r1.updated_context),
        )
    )
    assert r2.handled_by_worker is True
    assert "Calm" in r2.final_response
    assert "Shreyansh" in r2.final_response

    # Test D: Assessment history reuses active child Shreyansh
    r3 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-3",
            input_text="Show his assessment history.",
            input_source="chat",
            conversation_id="pconv-cdef",
            user_context=_parent_ctx(conv_ctx=r2.updated_context),
        )
    )
    assert r3.handled_by_worker is True
    assert "2 completed wellbeing assessment" in r3.final_response
    assert ex.calls[-1]["parameters"]["childProfileId"] == 1

    # Test E & F: Navigation with child context & "Open that report"
    r4 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-4",
            input_text="Navigate me to the weekly insights page of Shreyansh.",
            input_source="voice",
            conversation_id="pconv-cdef",
            user_context=_parent_ctx(conv_ctx=r3.updated_context),
        )
    )
    assert r4.navigation_route == "/Parent/WeeklyInsights?childId=1"

    r5 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-5",
            input_text="Open that report.",
            input_source="voice",
            conversation_id="pconv-cdef",
            user_context=_parent_ctx(conv_ctx=r1.updated_context),
        )
    )
    assert r5.navigation_route == "/Parent/WeeklyInsights?childId=1"


@pytest.mark.asyncio
async def test_h8_g_missing_report_does_not_fabricate() -> None:
    """Test G: Missing report returns honest NoData message without fabrication."""
    runtime, _ = _make_runtime(_H8ActionExecutor(missing_report_for_child_id=1))
    r1 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-g1",
            input_text="Fetch weekly insights of Shreyansh.",
            input_source="voice",
            conversation_id="pconv-g",
            user_context=_parent_ctx(),
        )
    )
    assert "couldn't find a generated weekly report" in r1.final_response

    r2 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-g2",
            input_text="What was his most common mood?",
            input_source="voice",
            conversation_id="pconv-g",
            user_context=_parent_ctx(conv_ctx=r1.updated_context),
        )
    )
    assert "no mood check-in data" in r2.final_response.lower()


@pytest.mark.asyncio
async def test_h8_h_unlinked_child_name_denied() -> None:
    """Test H: Accessing an unlinked child name does not fall back to another child."""
    runtime, ex = _make_runtime()
    res = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-h",
            input_text="Fetch weekly insights of Aarav.",
            input_source="voice",
            conversation_id="pconv-h",
            user_context=_parent_ctx(),
        )
    )
    assert res.handled_by_worker is True
    assert "couldn't find a child named Aarav" in res.final_response
    assert len(ex.calls) == 0


@pytest.mark.asyncio
async def test_h8_k_context_switching_to_other_child() -> None:
    """Test K: Switching to 'the other child' updates active child and subsequent queries."""
    runtime, ex = _make_runtime()
    r1 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-k1",
            input_text="Fetch weekly insights of Shreyansh.",
            input_source="chat",
            conversation_id="pconv-k",
            user_context=_parent_ctx(),
        )
    )
    assert r1.updated_context is not None
    assert r1.updated_context.active_child_profile_id == 1

    r2 = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-k2",
            input_text="Show weekly insights for the other child.",
            input_source="chat",
            conversation_id="pconv-k",
            user_context=_parent_ctx(conv_ctx=r1.updated_context),
        )
    )
    assert "Ananya" in r2.final_response
    assert ex.calls[-1]["parameters"]["childProfileId"] == 2
    assert r2.updated_context is not None
    assert r2.updated_context.active_child_profile_id == 2


@pytest.mark.asyncio
async def test_h8_j_voice_assistant_cross_channel_continuity() -> None:
    """Test J/L: Voice MindCareAssistant loads worker context, resolves Shreyansh, and publishes navigation."""
    runtime, _ = _make_runtime()
    nav_events: list[str] = []

    class _FakeVoiceApi:
        def __init__(self) -> None:
            self.saved_contexts: list[dict] = []

        async def get_session_context(self, session_id: str, role: str, user_id: str, child_profile_id: int | None = None):
            from apps.agent.mindcare_client import MindCareSessionContext
            return MindCareSessionContext(
                session_id=session_id,
                conversation_id="pconv-shared",
                role="parent_buddy",
                user_id=user_id,
                formatted_context="Parent profile",
            )

        async def get_worker_context(self, session_id: str, conversation_id: str | None = None):
            return {
                "user_id": "parent-1",
                "user_role": "Parent",
                "linked_children": [
                    {"child_profile_id": 1, "child_name": "Shreyansh"},
                    {"child_profile_id": 2, "child_name": "Ananya"},
                ],
                "conversation_context": {
                    "conversation_id": "pconv-shared",
                    "active_child_profile_id": 1,
                    "active_child_name": "Shreyansh",
                },
            }

        async def save_worker_context(self, session_id: str, payload: dict) -> bool:
            self.saved_contexts.append(payload)
            return True

    fake_api = _FakeVoiceApi()
    assistant = MindCareAssistant(
        settings=Settings(),
        mode="parent_buddy",
        user_id="parent-1",
        session_id="vs-1",
        api_client=fake_api,  # type: ignore[arg-type]
        worker_runtime=runtime,
        on_navigation=lambda route: nav_events.append(route),
    )
    await assistant.load_backend_context()

    d1 = await assistant.evaluate_capability("Fetch weekly insights of Shreyansh.")
    assert d1.requires_capability is True
    assert d1.conversational_reply is not None
    assert "Shreyansh" in d1.conversational_reply
    assert len(fake_api.saved_contexts) == 1

    d2 = await assistant.evaluate_capability("Navigate me to that page.")
    assert d2.requires_capability is True
    assert nav_events == ["/Parent/WeeklyInsights?childId=1"]


@pytest.mark.asyncio
async def test_h8_daily_insights_natural_phrasing_navigation() -> None:
    """'Go to the daily insights page' works even if classifier treats it as conversation."""
    specs = [
        CapabilitySpec(
            capability_id="navigation.open_page",
            name="Nav",
            allowed_roles=["Child", "Parent"],
            required_parameters=["routeKey"],
        )
    ]

    class _ConvoOnlyClassifier(IntentClassifier):
        async def classify(self, input_text: str, user_role: str, current_route: str | None = None, page_context: dict[str, Any] | None = None) -> IntentResult:
            return IntentResult(intent_type=IntentType.CONVERSATION, is_action_oriented=False)

    class _NavExecutor(CapabilityExecutor):
        async def execute(self, capability_id: str, parameters: dict[str, Any], execution_context: dict[str, Any]) -> CapabilityExecutionResult:
            rk = parameters.get("routeKey")
            cid = parameters.get("childProfileId")
            route = f"/Parent/DailyWellbeingSummary?childId={cid}" if rk == "parent_daily_summary" else "/Parent/Index"
            return CapabilityExecutionResult(
                execution_id="exec-nav",
                capability_id=capability_id,
                success=True,
                summary=f"Opening {rk}.",
                result_data={"route": route, "page": rk, "childProfileId": cid},
            )

    runtime = WorkerRuntimeService(
        capability_client=_H8CapabilityClient(specs),
        executor=_NavExecutor(),
        state_store=InMemoryWorkflowStateStore(),
        main_agent=MainAIAgent(classifier=_ConvoOnlyClassifier(), capability_client=_H8CapabilityClient(specs)),
    )
    res = await runtime.handle_turn(
        MainAgentRequest(
            request_id="req-daily-nav",
            input_text="Go to the daily insights page",
            input_source="chat",
            conversation_id="pconv-nav",
            user_context=_parent_ctx(active_child_id=1),
        )
    )
    assert res.handled_by_worker is True
    assert res.navigation_route == "/Parent/DailyWellbeingSummary?childId=1"


@pytest.mark.asyncio
async def test_h8_resumed_voice_session_does_not_repeat_greeting() -> None:
    """When resuming an existing conversation after navigation/refresh, on_enter stays quiet."""
    spoken: list[str] = []

    class _FakeResumedApi:
        async def get_session_context(self, session_id: str, role: str, user_id: str, child_profile_id: int | None = None):
            from apps.agent.mindcare_client import MindCareSessionContext
            return MindCareSessionContext(
                session_id=session_id,
                conversation_id="conv-resumed-1",
                role="child_buddy",
                user_id=user_id,
                recent_conversation=[{"sender": "child", "message": "Take me to my mood page"}],
            )

        async def get_worker_context(self, session_id: str, conversation_id: str | None = None):
            return {
                "user_id": "child-1",
                "user_role": "Child",
                "child_profile_id": 1,
                "conversation_context": {
                    "conversation_id": "conv-resumed-1",
                    "last_navigated_route": "/Child/Mood",
                    "recent_history": [{"sender": "child", "message": "Take me to my mood page"}],
                },
            }

    assistant = MindCareAssistant(
        settings=Settings(),
        mode="child_buddy",
        user_id="child-1",
        session_id="vs-resumed",
        api_client=_FakeResumedApi(),  # type: ignore[arg-type]
        on_text_fallback=lambda text: spoken.append(text),
    )
    await assistant.on_enter()
    assert spoken == []
