"""Deterministic tests for V3.2 Emotion Intelligence Engine."""

from __future__ import annotations

import asyncio
import json

import pytest

from apps.agent import safety
from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.baseline_manager import AcousticBaselineManager
from apps.agent.emotion.emotion_config import EmotionConfig
from apps.agent.emotion.emotion_engine import EmotionIntelligenceEngine
from apps.agent.emotion.emotion_models import (
    ConversationTurnContext,
    EmotionAnalysisInput,
    EmotionCueObservation,
    GeminiEmotionInterpretation,
    TranscriptInput,
)
from apps.agent.language import Language
from apps.agent.mindcare_intelligence import MindCareVoiceIntelligence, VoiceTurn


def _good_acoustic(**overrides) -> AcousticObservation:
    defaults = {
        "duration_ms": 2500.0,
        "speech_duration_ms": 2100.0,
        "silence_duration_ms": 400.0,
        "speaking_rate_wpm": 135.0,
        "rms_energy_mean": 0.04,
        "rms_energy_variance": 0.002,
        "pitch_mean_hz": 220.0,
        "pitch_median_hz": 218.0,
        "pitch_std_hz": 18.0,
        "pitch_range_hz": 65.0,
        "voiced_frame_ratio": 0.72,
        "pause_count": 1,
        "average_pause_duration_ms": 250.0,
        "longest_pause_duration_ms": 250.0,
        "analysis_quality": "good",
        "sample_rate": 16000,
    }
    return AcousticObservation(**(defaults | overrides))


# --- Verbal interpretation ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I feel really low today and want to cry.", "sadness"),
        ("I won the science quiz! So excited!", "excitement"),
        ("I tried so many times and I cannot do it!", "frustration"),
        ("I'm scared about tomorrow's exam.", "nervousness"),
        ("We had lunch and then played cricket after school.", "uncertain"),
    ],
)
async def test_verbal_cues_english(text: str, expected: str):
    engine = EmotionIntelligenceEngine()
    res = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text=text, language="en"),
            acoustic_observations=_good_acoustic(),
        )
    )
    assert res.possible_state == expected
    assert 0.0 <= res.confidence <= 0.85


async def test_negation_past_tense_questions_and_corrections():
    engine = EmotionIntelligenceEngine()

    neg = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="I am not sad at all.", language="en"),
        )
    )
    assert neg.possible_state == "uncertain"
    assert neg.self_report_present is True

    past = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="Yesterday the thunderstorm was scary.", language="en"),
        )
    )
    assert past.possible_state == "uncertain"

    question = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="Why do people feel sadness sometimes?", language="en"),
        )
    )
    assert question.possible_state == "uncertain"

    correction = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="No, I'm not frustrated, actually I'm fine.", language="en"),
        )
    )
    assert correction.possible_state == "uncertain"
    assert correction.child_correction is True
    assert correction.requires_clarification is False


async def test_sarcasm_or_ambiguous_with_mocked_provider():
    async def mock_analyze(_req: str) -> GeminiEmotionInterpretation:
        return GeminiEmotionInterpretation(
            possible_state="uncertain",
            confidence=0.32,
            verbal_evidence=["Wording appears sarcastic or ambiguous."],
            requires_clarification=True,
        )

    engine = EmotionIntelligenceEngine(analyze=mock_analyze)
    res = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="Oh great, another pop quiz.", language="en"),
        )
    )
    assert res.possible_state == "uncertain"
    assert res.requires_clarification is True


# --- Acoustic evidence & conflict handling ---


async def test_acoustic_missing_poor_silent_and_conflict():
    engine = EmotionIntelligenceEngine()

    # Missing acoustic data -> still usable verbal cue, conservative confidence
    no_ac = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="I feel really low today.", language="en"),
            acoustic_observations=None,
        )
    )
    assert no_ac.possible_state == "sadness"
    assert no_ac.confidence <= 0.68

    # Insufficient quality -> ignored gracefully
    poor = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="I feel really low today.", language="en"),
            acoustic_observations=_good_acoustic(analysis_quality="insufficient"),
        )
    )
    assert poor.evidence.acoustic == []

    # Silent audio + excitement verbal cue -> conflicting evidence -> uncertain
    silent_conflict = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="I won! So excited!", language="en"),
            acoustic_observations=_good_acoustic(
                speech_duration_ms=0.0, silence_duration_ms=2500.0, pitch_mean_hz=None
            ),
        )
    )
    assert silent_conflict.possible_state == "uncertain"
    assert silent_conflict.conflicting_evidence
    assert silent_conflict.uncertainty == "high"


async def test_partial_acoustics_are_not_forwarded_to_context_provider():
    requests: list[dict] = []

    async def capture(request: str) -> GeminiEmotionInterpretation:
        requests.append(json.loads(request))
        return GeminiEmotionInterpretation()

    engine = EmotionIntelligenceEngine(analyze=capture)
    await engine.evaluate(
        EmotionAnalysisInput(
            session_id="partial-audio",
            transcript=TranscriptInput(text="I had a quiet day."),
            acoustic_observations=_good_acoustic(analysis_quality="partial"),
        )
    )
    assert len(requests) == 1
    assert requests[0]["acoustic_summary"] is None


async def test_acoustic_baseline_relative_changes_and_missing_pitch():
    engine = EmotionIntelligenceEngine()
    for _ in range(3):
        await engine.evaluate(EmotionAnalysisInput(
            session_id="s-base",
            transcript=TranscriptInput(text="We played cricket today.", language="en"),
            acoustic_observations=_good_acoustic(rms_energy_mean=0.03, speaking_rate_wpm=120.0),
        ))
    # A baseline-relative deviation is reported without classifying the acoustic feature.
    res = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s-base",
            transcript=TranscriptInput(text="I tried so many times and cannot do it!", language="en"),
            acoustic_observations=_good_acoustic(
                rms_energy_mean=0.08,
                speaking_rate_wpm=180.0,
                pitch_mean_hz=None,
                longest_pause_duration_ms=750.0,
            ),
        )
    )
    joined = " ".join(res.evidence.acoustic)
    assert "baseline" in joined
    assert "pause" in joined
    assert "Pitch could not be reliably estimated" in joined


async def test_personalized_baseline_is_used_but_child_correction_wins():
    manager = AcousticBaselineManager()
    engine = EmotionIntelligenceEngine(baseline_manager=manager)
    for _ in range(3):
        await engine.evaluate(
            EmotionAnalysisInput(
                session_id="session-one",
                user_id="tenant-one",
                child_profile_id=7,
                transcript=TranscriptInput(text="We played outside."),
                acoustic_observations=_good_acoustic(
                    rms_energy_mean=0.04, speech_rms_energy_median=0.04
                ),
            )
        )

    result = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="session-two",
            user_id="tenant-one",
            child_profile_id=7,
            transcript=TranscriptInput(text="No, I'm not sad, actually I'm fine."),
            acoustic_observations=_good_acoustic(
                rms_energy_mean=0.01, speech_rms_energy_median=0.01
            ),
        )
    )
    assert result.possible_state == "uncertain"
    assert result.child_correction is True
    assert result.requires_clarification is False
    assert any("child's established baseline" in item for item in result.evidence.acoustic)


# --- Multilingual ---


@pytest.mark.parametrize(
    ("text", "lang", "expected"),
    [
        ("मुझे आज बहुत डर लग रहा है।", "hi", "nervousness"),
        ("आज मैं बहुत खुश हूँ, हम जीत गए!", "hi", "excitement"),
        ("Aaj maths ka homework nahi ho raha, bahut pareshan hoon.", "hinglish", "frustration"),
        ("Main thoda udaas hoon aaj.", "hinglish", "sadness"),
        ("...", "unknown", "uncertain"),
    ],
)
async def test_multilingual_hindi_hinglish_and_ambiguous(text: str, lang: str, expected: str):
    engine = EmotionIntelligenceEngine()
    res = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s-ml",
            transcript=TranscriptInput(text=text, language=lang),
        )
    )
    assert res.possible_state == expected
    assert res.language == lang


# --- Reliability, provider failures, session isolation, concurrency ---


async def test_provider_failures_fall_back_gracefully():
    async def invalid_output(_req: str):
        return {"bad": "schema"}  # type: ignore[return-value]

    async def timeout_output(_req: str) -> GeminiEmotionInterpretation:
        await asyncio.sleep(0.2)
        return GeminiEmotionInterpretation()

    async def rate_limit_output(_req: str) -> GeminiEmotionInterpretation:
        raise RuntimeError("429 RESOURCE_EXHAUSTED")

    for fn in (invalid_output, timeout_output, rate_limit_output):
        engine = EmotionIntelligenceEngine(
            analyze=fn, config=EmotionConfig(provider_timeout_s=0.02)
        )
        res = await engine.evaluate(
            EmotionAnalysisInput(
                session_id="s-err",
                transcript=TranscriptInput(text="I feel really low today.", language="en"),
            )
        )
        assert res.possible_state == "sadness"
        assert (engine.provider_failures + engine.provider_timeouts) == 1


async def test_malformed_nan_confidence_and_session_isolation():
    obs = EmotionCueObservation(confidence=float("nan"))
    assert obs.confidence == 0.0
    json.dumps(obs.model_dump())

    engine = EmotionIntelligenceEngine()
    res = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="session-A",
            transcript=TranscriptInput(text="I feel really low today.", language="en"),
            recent_turns=[
                ConversationTurnContext(speaker="child", text="other session", session_id="session-B"),
                ConversationTurnContext(speaker="child", text="same session", session_id="session-A"),
            ],
        )
    )
    assert any("1 recent session turn" in c for c in res.evidence.contextual)


async def test_concurrent_sessions_and_cancellation():
    engine = EmotionIntelligenceEngine()

    async def run_one(sid: str, text: str):
        return await engine.evaluate(
            EmotionAnalysisInput(
                session_id=sid,
                transcript=TranscriptInput(text=text, language="en"),
                acoustic_observations=_good_acoustic(),
            )
        )

    r1, r2 = await asyncio.gather(
        run_one("s1", "I won! So excited!"),
        run_one("s2", "I'm scared about tomorrow."),
    )
    assert r1.possible_state == "excitement"
    assert r2.possible_state == "nervousness"

    async def slow_provider(_req: str) -> GeminiEmotionInterpretation:
        await asyncio.sleep(1.0)
        return GeminiEmotionInterpretation()

    slow_engine = EmotionIntelligenceEngine(analyze=slow_provider)
    task = asyncio.create_task(
        slow_engine.evaluate(
            EmotionAnalysisInput(
                session_id="s-cancel",
                transcript=TranscriptInput(text="Hello", language="en"),
            )
        )
    )
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --- Safety & Parent Buddy isolation ---


async def test_safety_and_parent_buddy_isolation():
    # Safety remains authoritative regardless of emotion cues
    assert safety.classify_utterance("I feel frustrated and want to hurt myself") == safety.SafetyTier.IMMEDIATE_DANGER
    assert "112" in safety.immediate_danger_response("child_buddy", Language.ENGLISH)

    # Parent Buddy never initializes emotion_engine inside MindCareVoiceIntelligence
    parent_intel = MindCareVoiceIntelligence(
        analyze=None,
        api_client=None,
        session_id="p1",
        mode="parent_buddy",
        emotion_engine=EmotionIntelligenceEngine(),
    )
    await parent_intel.start()
    parent_intel.submit(VoiceTurn("t1", "My child seemed sad today.", ""))
    await parent_intel.close(timeout=1.0)
    assert parent_intel.latest_emotion_cue is None

    # Child Buddy keeps emotion cue transient (not in guidance or snapshot)
    child_intel = MindCareVoiceIntelligence(
        analyze=None,
        api_client=None,
        session_id="c1",
        mode="child_buddy",
        emotion_engine=EmotionIntelligenceEngine(),
    )
    await child_intel.start()
    child_intel.submit(VoiceTurn("t1", "I won! So excited!", ""))
    await asyncio.sleep(0.05)
    assert child_intel.latest_emotion_cue is not None
    assert child_intel.latest_emotion_cue.possible_state == "excitement"
    assert "emotion" not in child_intel.snapshot()
    await child_intel.close(timeout=1.0)
    assert child_intel.latest_emotion_cue is None


from apps.agent.emotion.response_adapter import adapt_response_guidance


async def test_sarcastic_positive_utterance_with_flat_acoustics_and_guidance():
    engine = EmotionIntelligenceEngine()
    for _ in range(3):
        await engine.evaluate(
            EmotionAnalysisInput(
                session_id="sarc-1",
                transcript=TranscriptInput(text="Hi Buddy, I am ready to talk."),
                acoustic_observations=AcousticObservation(
                    duration_ms=1500,
                    speech_duration_ms=1200,
                    rms_energy_mean=0.10,
                    pitch_std_hz=25.0,
                    analysis_quality="good",
                ),
            )
        )
    # Turn 2: Child sarcastically says "Oh, it was excellent." with flat pitch & low energy
    cue = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="sarc-1",
            transcript=TranscriptInput(text="Oh, it was excellent."),
            acoustic_observations=AcousticObservation(
                duration_ms=1500,
                speech_duration_ms=1200,
                rms_energy_mean=0.04,
                pitch_std_hz=8.0,
                analysis_quality="good",
            ),
        )
    )
    assert cue.possible_sarcasm is True
    assert cue.possible_state == "uncertain"
    guidance = adapt_response_guidance(cue, session_id="sarc-1")
    assert "positive phrasing" in guidance.lower()
    assert "possible_sarcasm" not in guidance.lower()
    assert "confidence" not in guidance.lower()


async def test_sarcastic_tone_flagged_by_gemini_interpretation():
    async def _mock_gemini(_payload: str) -> GeminiEmotionInterpretation:
        return GeminiEmotionInterpretation(
            possible_state="frustration",
            possible_sarcasm=True,
            confidence=0.65,
            verbal_evidence=["Child said 'it was excellent' in a self-mocking context."],
        )

    engine = EmotionIntelligenceEngine(analyze=_mock_gemini)
    cue = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="sarc-2",
            transcript=TranscriptInput(text="It was excellent."),
        )
    )
    assert cue.possible_sarcasm is True
    guidance = adapt_response_guidance(cue, session_id="sarc-2")
    assert "positive phrasing" in guidance.lower()
    assert "frustration" not in guidance.lower()
