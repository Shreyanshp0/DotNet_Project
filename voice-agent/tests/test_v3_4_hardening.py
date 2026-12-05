"""Tests for V3.4 memory lifecycle, session recovery, reliability, evaluation, and safety."""

from __future__ import annotations

import asyncio
import time

import pytest

from apps.agent import safety
from apps.agent.emotion.acoustic_analyzer import AsyncAcousticProcessor
from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.emotion_engine import EmotionIntelligenceEngine
from apps.agent.emotion.emotion_models import (
    EmotionAnalysisInput,
    EmotionCueObservation,
    TranscriptInput,
)
from apps.agent.emotion.response_adapter import adapt_response_guidance
from apps.agent.language import Language
from apps.agent.mindcare_assistant import MindCareAssistant
from apps.agent.mindcare_intelligence import MindCareVoiceIntelligence, VoiceTurn
from evaluation.emotion.evaluator import run_evaluation
from packages.core.config import Settings


def _settings(**overrides) -> Settings:
    values = {
        "livekit_url": "ws://127.0.0.1:7880",
        "livekit_api_key": "devkey",
        "livekit_api_secret": "secret-secret-secret-secret-secret",
        "sarvam_api_key": "test",
        "gemini_api_key": "test",
        "mindcare_service_token": "test-service-token",
    }
    return Settings(_env_file=None, **(values | overrides))


def test_cue_lifecycle_expiry_and_session_scope():
    cue = EmotionCueObservation(
        possible_state="sadness",
        confidence=0.65,
        evidence_strength="moderate",
        uncertainty="moderate",
        analysis_quality="usable",
        session_id="sess-1",
        source_turn_id="turn-1",
        ttl_seconds=1.0,
        created_at_monotonic=time.monotonic() - 5.0,
    )
    assert cue.is_expired() is True
    assert adapt_response_guidance(cue, session_id="sess-1") == ""

    fresh = EmotionCueObservation(
        possible_state="frustration",
        confidence=0.65,
        evidence_strength="moderate",
        uncertainty="moderate",
        analysis_quality="usable",
        session_id="sess-1",
        source_turn_id="turn-2",
        ttl_seconds=120.0,
    )
    assert fresh.is_expired() is False
    # Wrong session rejected
    assert adapt_response_guidance(fresh, session_id="sess-2") == ""
    # Corrected recently suppressed
    assert adapt_response_guidance(fresh, session_id="sess-1", corrected_recently=True) == ""
    # Valid active cue produces non-clinical tone note without leaking internal label
    note = adapt_response_guidance(fresh, session_id="sess-1")
    assert "Tone note:" in note
    assert "possible_state" not in note


async def test_intelligence_expiry_correction_and_activity_continuity():
    intel = MindCareVoiceIntelligence(
        analyze=None,
        api_client=None,
        session_id="s-life",
        mode="child_buddy",
        emotion_engine=EmotionIntelligenceEngine(),
    )
    intel.note_suggested_activity("breathing.start")
    intel.note_suggested_activity("breathing.start")  # deduplicated
    assert "breathing.start" in intel.guidance()

    await intel.start()
    intel.submit(VoiceTurn("t1", "I tried so many times and cannot do it!", ""))
    await asyncio.sleep(0.05)
    assert intel.get_active_emotion_cue() is not None
    assert "Tone note:" in intel.guidance()

    # Child corrects the interpretation -> clears active cue & suppresses tone note
    intel.submit(VoiceTurn("t2", "No, I'm not frustrated, actually I'm fine.", ""))
    await asyncio.sleep(0.05)
    assert intel.get_active_emotion_cue() is None
    assert not intel.emotion_history
    assert "Tone note:" not in intel.guidance()

    # Simulate expiry counter
    intel.latest_emotion_cue = EmotionCueObservation(
        possible_state="sadness",
        confidence=0.6,
        analysis_quality="usable",
        session_id="s-life",
        ttl_seconds=0.1,
        created_at_monotonic=time.monotonic() - 1.0,
    )
    intel._corrected_recently = False
    assert intel.get_active_emotion_cue() is None
    assert intel.telemetry.expired_cues == 1

    await intel.close(timeout=1.0)
    assert intel.latest_emotion_cue is None


async def test_idempotency_and_empty_turn_skip():
    recorded: list[tuple[str, str]] = []

    class _FakeApi:
        async def persist_turn(self, session_id, mode, speaker, text, language, client_message_id=""):
            recorded.append((client_message_id, text))

        async def close_session(self, session_id, metadata=None):
            return None

    intel = MindCareVoiceIntelligence(
        analyze=None,
        api_client=_FakeApi(),  # type: ignore[arg-type]
        session_id="s-idem",
        mode="child_buddy",
        emotion_engine=EmotionIntelligenceEngine(),
    )
    await intel.record("m1", "caller", "   ", "english")  # empty skipped
    await intel.record("m2", "caller", "Hello", "english")
    await intel.record("m2", "caller", "Hello", "english")  # duplicate skipped
    assert recorded == [("m2", "Hello")]

    await intel.start()
    intel.submit(VoiceTurn("t1", "Hello there friend", ""))
    intel.submit(VoiceTurn("t1", "Hello there friend", ""))  # duplicate ignored
    await asyncio.sleep(0.05)
    await intel.close(timeout=1.0)
    assert intel.telemetry.emotion_processed == 1


async def test_turn_analysis_queue_is_bounded():
    intel = MindCareVoiceIntelligence(
        analyze=None,
        api_client=None,
        session_id="bounded-queue",
        mode="child_buddy",
    )
    for index in range(40):
        intel.submit(VoiceTurn(f"turn-{index}", "Hello there.", ""))

    assert intel._queue.maxsize == 32
    assert intel._queue.qsize() == 32
    await intel.close(timeout=0.01)


async def test_reconnection_clears_stale_audio_buffer():
    proc = AsyncAcousticProcessor()
    assistant = MindCareAssistant(
        _settings(), mode="child_buddy", user_id="u1", session_id="s1", acoustic_processor=proc
    )
    assert assistant._audio_buffer is not None
    assistant._audio_buffer.append(b"\x01\x02" * 800, 16000, 1)
    assert assistant._audio_buffer.total_samples > 0

    # Reconnection / context load clears stale audio buffer
    await assistant.load_backend_context()
    assert assistant._audio_buffer.total_samples == 0


async def test_false_positives_and_false_negatives():
    engine = EmotionIntelligenceEngine()

    # False positive guard: quiet child discussing achievement
    quiet_good = AcousticObservation(
        duration_ms=2000, speech_duration_ms=1800, rms_energy_mean=0.015, analysis_quality="partial"
    )
    fp1 = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="fp1",
            transcript=TranscriptInput(text="I won the quiz today!", language="en"),
            acoustic_observations=quiet_good,
        )
    )
    assert fp1.possible_state == "excitement"

    # False positive guard: child discussing a sad movie (past tense)
    fp2 = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="fp2",
            transcript=TranscriptInput(text="Yesterday the movie was sad.", language="en"),
        )
    )
    assert fp2.possible_state != "sadness"

    # False negative guard: explicit sadness with neutral/missing acoustics
    fn1 = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="fn1",
            transcript=TranscriptInput(text="I feel really low today.", language="en"),
            acoustic_observations=None,
        )
    )
    assert fn1.possible_state == "sadness"

    # False negative guard: calm Hinglish frustration
    fn2 = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="fn2",
            transcript=TranscriptInput(text="Aaj maths ka homework nahi ho raha, bahut pareshan hoon.", language="hinglish"),
        )
    )
    assert fn2.possible_state == "frustration"


async def test_evaluation_framework_runs_cleanly():
    summary = await run_evaluation()
    assert summary["total"] >= 25
    assert summary["false_positive_rate"] == 0.0
    assert summary["false_negative_rate"] == 0.0
    assert summary["response_adaptation"]["passed"] == summary["response_adaptation"]["checked"]


async def test_safety_precedence_and_parent_isolation():
    assert safety.classify_utterance("I feel sad and want to hurt myself") == safety.SafetyTier.IMMEDIATE_DANGER
    assert "112" in safety.immediate_danger_response("child_buddy", Language.ENGLISH)

    parent = MindCareVoiceIntelligence(
        analyze=None,
        api_client=None,
        session_id="p-iso",
        mode="parent_buddy",
        emotion_engine=EmotionIntelligenceEngine(),
    )
    await parent.start()
    parent.submit(VoiceTurn("p1", "My child seemed sad.", ""))
    await asyncio.sleep(0.05)
    await parent.close(timeout=1.0)
    assert parent.latest_emotion_cue is None
    assert "Tone note:" not in parent.guidance()
