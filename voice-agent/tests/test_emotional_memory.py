from __future__ import annotations

from apps.agent.emotion.emotion_models import EmotionCueObservation, EmotionEvidence
from apps.agent.mindcare_client import MindCareApiClient
from apps.agent.mindcare_intelligence import MindCareVoiceIntelligence, VoiceTurn


class _Response:
    status = 200

    def __init__(self, body: dict):
        self._body = body

    async def json(self) -> dict:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _ApiSession:
    def __init__(self, body: dict):
        self.body = body
        self.calls: list[tuple[str, str, dict | None]] = []

    def request(self, method: str, url: str, *, json: dict | None = None, headers=None):
        self.calls.append((method, url, json))
        return _Response(self.body)


class _MemoryApi:
    def __init__(self):
        self.persisted: list[tuple[str, str, dict]] = []
        self.corrected: list[tuple[str, str]] = []

    async def persist_emotional_observation(self, session_id: str, source_turn_id: str, body: dict):
        self.persisted.append((session_id, source_turn_id, body))
        return True

    async def correct_emotional_observation(self, session_id: str, source_turn_id: str):
        self.corrected.append((session_id, source_turn_id))
        return True


class _EmotionEngine:
    provider_timeouts = 0
    provider_failures = 0

    def __init__(self, cues: list[EmotionCueObservation]):
        self._cues = iter(cues)

    async def evaluate(self, _emotion_request):
        return next(self._cues)


def _cue(turn_id: str, **overrides) -> EmotionCueObservation:
    fields = {
        "possible_state": "nervousness",
        "source_turn_id": turn_id,
        "analysis_quality": "usable",
        "interpretation_status": "supported",
        "evidence_strength": "strong",
        "uncertainty": "low",
        "self_report_present": True,
    }
    fields.update(overrides)
    return EmotionCueObservation(**fields)


async def test_api_client_posts_only_bounded_observation_metadata():
    session = _ApiSession({"persisted": True})
    client = MindCareApiClient("http://mindcare", session=session)  # type: ignore[arg-type]

    saved = await client.persist_emotional_observation(
        "session-1",
        "turn-1",
        {
            "origin": "ExplicitSelfReport",
            "state": "nervousness",
            "evidenceStrength": "strong",
            "evidenceQuality": "good",
            "analysisQuality": "usable",
            "uncertainty": "low",
        },
    )

    assert saved is True
    method, url, body = session.calls[0]
    assert method == "POST"
    assert url.endswith("/api/voice/emotional-observations")
    assert body is not None
    assert body["sessionId"] == "session-1"
    assert body["sourceTurnId"] == "turn-1"
    assert "transcript" not in body and "audio" not in body


async def test_child_self_report_is_persisted_and_an_inferred_correction_targets_prior_turn():
    api = _MemoryApi()
    correction = EmotionCueObservation(
        possible_state="uncertain",
        source_turn_id="turn-2",
        child_correction=True,
        analysis_quality="usable",
        interpretation_status="uncertain",
        uncertainty="high",
    )
    intelligence = MindCareVoiceIntelligence(
        analyze=None,
        api_client=api,  # type: ignore[arg-type]
        session_id="session-1",
        mode="child_buddy",
        emotion_engine=_EmotionEngine([_cue("turn-1"), correction]),  # type: ignore[arg-type]
    )

    await intelligence._process([VoiceTurn("turn-1", "I feel worried.", "")])
    await intelligence._process([VoiceTurn("turn-2", "No, I mean something else.", "")])

    assert api.persisted[0][1] == "turn-1"
    assert api.persisted[0][2]["origin"] == "ExplicitSelfReport"
    assert api.corrected == [("session-1", "turn-1")]


async def test_inference_requires_grounded_moderate_evidence():
    api = _MemoryApi()
    ser_only = _cue(
        "turn-ser",
        self_report_present=False,
        interpretation_status="tentative",
        evidence_strength="moderate",
        evidence_sources=[
            EmotionEvidence(source="ser", status="available", quality="good", state="nervousness")
        ],
    )
    partial_evidence = _cue(
        "turn-partial",
        self_report_present=False,
        interpretation_status="tentative",
        evidence_strength="moderate",
        evidence_sources=[
            EmotionEvidence(source="gemini", status="available", quality="partial", state="nervousness")
        ],
    )
    grounded = _cue(
        "turn-gemini",
        self_report_present=False,
        interpretation_status="tentative",
        evidence_strength="moderate",
        evidence_sources=[
            EmotionEvidence(source="gemini", status="available", quality="good", state="nervousness")
        ],
    )
    intelligence = MindCareVoiceIntelligence(
        analyze=None,
        api_client=api,  # type: ignore[arg-type]
        session_id="session-1",
        mode="child_buddy",
        emotion_engine=_EmotionEngine([ser_only, partial_evidence, grounded]),  # type: ignore[arg-type]
    )

    await intelligence._process([VoiceTurn("turn-ser", "Some words.", "")])
    await intelligence._process([VoiceTurn("turn-partial", "I had a difficult day.", "")])
    await intelligence._process([VoiceTurn("turn-gemini", "I had a difficult day.", "")])

    assert len(api.persisted) == 1
    assert api.persisted[0][1] == "turn-gemini"
    assert api.persisted[0][2]["origin"] == "Inferred"


async def test_emotion_persistence_failure_does_not_break_turn_processing():
    class _UnavailableApi(_MemoryApi):
        async def persist_emotional_observation(self, session_id: str, source_turn_id: str, body: dict):
            raise TimeoutError("backend unavailable")

    intelligence = MindCareVoiceIntelligence(
        analyze=None,
        api_client=_UnavailableApi(),  # type: ignore[arg-type]
        session_id="session-1",
        mode="child_buddy",
        emotion_engine=_EmotionEngine([_cue("turn-timeout")]),  # type: ignore[arg-type]
    )

    await intelligence._process([VoiceTurn("turn-timeout", "I feel worried.", "")])

    assert intelligence.latest_emotion_cue is not None
    assert intelligence.latest_emotion_cue.source_turn_id == "turn-timeout"

