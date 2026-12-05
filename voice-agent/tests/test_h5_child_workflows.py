"""H5 end-to-end child workflow tests for Main AI -> WorkerOrchestrator -> ASP.NET client."""

import pytest

from apps.agent.capabilities import CapabilityStatus, detect_capability_intent
from apps.agent.language import Language
from apps.agent.mindcare_assistant import MindCareAssistant
from apps.agent.orchestrator import build_child_orchestrator
from packages.core.config import Settings


class FakeAspNetClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def execute_capability(
        self,
        capability_id: str,
        parameters: dict,
        session_id: str,
        correlation_id: str,
        confirmed_by_user: bool = False,
        child_profile_id: int | None = None,
    ) -> dict:
        self.calls.append(
            {
                "capability_id": capability_id,
                "parameters": parameters,
                "session_id": session_id,
                "correlation_id": correlation_id,
                "confirmed_by_user": confirmed_by_user,
                "child_profile_id": child_profile_id,
            }
        )
        if capability_id == "journal.submit" and not confirmed_by_user:
            return {
                "capabilityId": capability_id,
                "correlationId": correlation_id,
                "status": "NeedsConfirmation",
                "spokenSummary": "Please confirm before saving your journal.",
                "data": {"requiresConfirmation": True},
            }
        return {
            "capabilityId": capability_id,
            "correlationId": correlation_id,
            "status": "Completed",
            "spokenSummary": f"Completed {capability_id}",
            "data": {"capabilityId": capability_id, **parameters},
        }


def _make_settings() -> Settings:
    return Settings(
        google_api_key="test-key",
        livekit_url="ws://localhost:7880",
        livekit_api_key="devkey",
        livekit_api_secret="secret",
        mindcare_allowed_agent_modes="child_buddy,parent_buddy",
    )


def test_h5_intent_detection_separates_casual_emotion_from_explicit_requests() -> None:
    casual = detect_capability_intent(
        "I am feeling happy today.",
        mode="child_buddy",
        session_id="s1",
        user_id="u1",
        child_profile_id=1,
        language=Language.ENGLISH,
    )
    assert casual is None

    explicit_mood = detect_capability_intent(
        "Can you record my mood as Great?",
        mode="child_buddy",
        session_id="s1",
        user_id="u1",
        child_profile_id=1,
        language=Language.ENGLISH,
    )
    assert explicit_mood is not None
    assert explicit_mood.capability == "mood.record"
    assert explicit_mood.parameters.get("mood") == "Great"

    game_req = detect_capability_intent(
        "I am bored, can we play a game?",
        mode="child_buddy",
        session_id="s1",
        user_id="u1",
        child_profile_id=1,
        language=Language.ENGLISH,
    )
    assert game_req is not None
    assert game_req.capability == "game.start"
    assert game_req.parameters.get("gameType") == "Grounding"

    draft_req = detect_capability_intent(
        "Help me write about my day in my journal.",
        mode="child_buddy",
        session_id="s1",
        user_id="u1",
        child_profile_id=1,
        language=Language.ENGLISH,
    )
    assert draft_req is not None
    assert draft_req.capability == "journal.draft"


@pytest.mark.asyncio
async def test_h5_conversation_continuity_and_capability_callback() -> None:
    api = FakeAspNetClient()
    events: list[str] = []
    assistant = MindCareAssistant(
        settings=_make_settings(),
        mode="child_buddy",
        user_id="child-1",
        session_id="vs-1",
        child_profile_id=42,
        orchestrator=build_child_orchestrator(api),
        on_capability_result=lambda res: events.append(f"{res.capability}:{res.status.value}"),
    )

    offer = await assistant.evaluate_capability("I feel stressed. What can I do?")
    assert offer.requires_capability is True
    assert "breathing exercise" in (offer.conversational_reply or "").lower()
    assert len(api.calls) == 0

    accepted = await assistant.evaluate_capability("Yes")
    assert accepted.requires_capability is True
    assert accepted.capability_request is not None
    assert accepted.capability_request.capability == "breathing.start"
    assert len(api.calls) == 1
    assert api.calls[0]["capability_id"] == "breathing.start"
    assert events == ["breathing.start:completed"]


@pytest.mark.asyncio
async def test_h5_journal_submit_requires_confirmation_and_safety_blocks_handlers() -> None:
    api = FakeAspNetClient()
    assistant = MindCareAssistant(
        settings=_make_settings(),
        mode="child_buddy",
        user_id="child-1",
        session_id="vs-2",
        child_profile_id=42,
        orchestrator=build_child_orchestrator(api),
    )

    unconfirmed = await assistant.evaluate_capability("Save this in my journal")
    assert unconfirmed.requires_capability is True
    assert unconfirmed.capability_request is not None
    assert unconfirmed.capability_request.capability == "journal.submit"
    assert len(api.calls) == 0  # Worker held for confirmation before ASP.NET call

    confirmed = await assistant.evaluate_capability("yes")
    assert confirmed.requires_capability is True
    assert len(api.calls) == 1
    assert api.calls[0]["capability_id"] == "journal.submit"
    assert api.calls[0]["confirmed_by_user"] is True
