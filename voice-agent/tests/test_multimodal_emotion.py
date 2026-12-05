from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.emotion_engine import EmotionIntelligenceEngine
from apps.agent.emotion.emotion_models import (
    ConversationTurnContext,
    EmotionAnalysisInput,
    EmotionCueObservation,
    EmotionEvidence,
    GeminiEmotionInterpretation,
    PriorEmotionCue,
    TranscriptInput,
)
from apps.agent.emotion.response_adapter import adapt_response_guidance
from apps.agent.emotion.ser_models import SERPrediction
from apps.agent.emotion.valence_arousal import ValenceArousalObservation


def _good_acoustic(
    *,
    rms: float = 0.04,
    rate: float = 130.0,
    quality: str = "good",
) -> AcousticObservation:
    return AcousticObservation(
        duration_ms=2200.0,
        speech_duration_ms=1900.0,
        rms_energy_mean=rms,
        speech_rms_energy_median=rms,
        speaking_rate_wpm=rate,
        pitch_std_hz=18.0,
        analysis_quality=quality,
    )


def _ser_prediction(
    emotion: str = "sadness", confidence: float = 0.8
) -> SERPrediction:
    labels = ("neutral", "happiness", "anger", "sadness")
    remaining = (1.0 - confidence) / (len(labels) - 1)
    probabilities = {label: remaining for label in labels}
    probabilities[emotion] = confidence
    return SERPrediction(
        emotion=emotion,
        confidence=confidence,
        probabilities=probabilities,
        quality="good",
        uncertain=False,
    )


async def test_all_sources_reach_gemini_and_are_kept_separate():
    requests: list[dict] = []

    async def interpret(request: str) -> GeminiEmotionInterpretation:
        requests.append(json.loads(request))
        return GeminiEmotionInterpretation(
            possible_state="happiness",
            confidence=0.8,
            verbal_evidence=["The child explicitly reports feeling happy."],
            contextual_evidence=["A recent turn mentioned a result."],
            valence=0.7,
            valence_basis="verbal",
        )

    engine = EmotionIntelligenceEngine(analyze=interpret)
    result = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="all-sources",
            source_turn_id="turn-2",
            transcript=TranscriptInput(text="I feel happy about my result.", language="en"),
            acoustic_observations=_good_acoustic(),
            ser_prediction=_ser_prediction("sadness"),
            recent_turns=[
                ConversationTurnContext(
                    speaker="assistant", text="How did the result go?", session_id="all-sources"
                )
            ],
            prior_emotion_cue=PriorEmotionCue(
                possible_state="nervousness",
                interpretation_status="tentative",
                source_turn_id="turn-1",
                age_seconds=8.0,
            ),
        )
    )

    request = requests[0]
    assert request["transcript"]["language"] == "en"
    assert request["verbal_evidence"]["explicit_self_report"] is True
    assert request["ser_prediction"]["possible_state"] == "sadness"
    assert request["acoustic_summary"]["analysis_quality"] == "good"
    assert request["recent_turns"][0]["text"] == "How did the result go?"
    assert request["prior_emotion_cue"]["source_turn_id"] == "turn-1"
    assert request["preliminary_conflicts"]
    assert result.possible_state == "happiness"
    assert result.interpretation_status == "conflicting"
    assert result.requires_clarification is False
    assert {item.source for item in result.evidence_sources} == {
        "acoustic",
        "ser",
        "verbal",
        "gemini",
        "self_report",
        "context",
    }


async def test_explicit_sadness_survives_neutral_voice_prediction():
    engine = EmotionIntelligenceEngine()
    result = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="statement-first",
            transcript=TranscriptInput(text="I'm feeling really sad today.", language="en"),
            acoustic_observations=_good_acoustic(),
            ser_prediction=_ser_prediction("neutral"),
        )
    )

    assert result.possible_state == "sadness"
    assert result.self_report_present is True
    assert result.interpretation_status == "conflicting"
    assert result.requires_clarification is False
    assert result.valence_arousal.valence == -0.65
    assert result.valence_arousal.valence_basis == "explicit_self_report"


async def test_contextual_dimension_conflict_keeps_explicit_valence():
    async def interpret(_request: str) -> GeminiEmotionInterpretation:
        assert (
            json.loads(_request)["transcript"]["text"] == "I feel happy today."
        )
        return GeminiEmotionInterpretation(
            possible_state="uncertain",
            confidence=0.7,
            contextual_evidence=["The context is ambiguous."],
            valence=-0.8,
            valence_basis="context",
        )

    result = await EmotionIntelligenceEngine(analyze=interpret).evaluate(
        EmotionAnalysisInput(
            session_id="va-conflict",
            transcript=TranscriptInput(text="I feel happy today.", language="en"),
        )
    )

    assert result.valence_arousal.valence == 0.65
    assert result.valence_arousal.uncertainty == "high"
    assert result.interpretation_status == "conflicting"
    assert any(
        conflict.sources == ["self_report", "gemini"]
        for conflict in result.source_conflicts
    )


async def test_ungrounded_gemini_output_cannot_override_or_conflict_with_report():
    async def interpret(_request: str) -> GeminiEmotionInterpretation:
        assert (
            json.loads(_request)["transcript"]["text"] == "I feel happy today."
        )
        return GeminiEmotionInterpretation(
            possible_state="sadness",
            confidence=0.99,
            valence=-0.9,
            valence_basis="context",
        )

    result = await EmotionIntelligenceEngine(analyze=interpret).evaluate(
        EmotionAnalysisInput(
            session_id="ungrounded-gemini",
            transcript=TranscriptInput(text="I feel happy today.", language="en"),
        )
    )

    assert result.possible_state == "happiness"
    assert result.valence_arousal.valence == 0.65
    assert result.interpretation_status == "supported"
    gemini_source = next(item for item in result.evidence_sources if item.source == "gemini")
    assert gemini_source.status == "rejected"


async def test_grounded_gemini_correction_clears_an_earlier_inferred_cue():
    async def interpret(_request: str) -> GeminiEmotionInterpretation:
        assert (
            json.loads(_request)["transcript"]["text"]
            == "No, that's not what I meant."
        )
        return GeminiEmotionInterpretation(
            possible_state="sadness",
            confidence=0.9,
            verbal_evidence=["The child corrects an earlier interpretation."],
            child_corrected_earlier_cue=True,
        )

    result = await EmotionIntelligenceEngine(analyze=interpret).evaluate(
        EmotionAnalysisInput(
            session_id="model-correction",
            transcript=TranscriptInput(text="No, that's not what I meant.", language="en"),
        )
    )

    assert result.possible_state == "uncertain"
    assert result.child_correction is True
    assert result.requires_clarification is False
    assert result.valence_arousal.valence is None


async def test_grounded_gemini_dimensions_are_optional_contextual_evidence():
    async def interpret(_request: str) -> GeminiEmotionInterpretation:
        assert (
            json.loads(_request)["transcript"]["text"] == "I had a difficult day."
        )
        return GeminiEmotionInterpretation(
            possible_state="sadness",
            confidence=0.7,
            verbal_evidence=["The child describes a difficult day."],
            valence=-0.6,
            valence_basis="verbal",
            arousal=0.4,
            arousal_basis="context",
        )

    result = await EmotionIntelligenceEngine(analyze=interpret).evaluate(
        EmotionAnalysisInput(
            session_id="va-gemini",
            transcript=TranscriptInput(text="I had a difficult day.", language="en"),
        )
    )

    assert result.possible_state == "sadness"
    assert result.valence_arousal.valence == -0.6
    assert result.valence_arousal.valence_basis == "gemini_context"
    assert result.valence_arousal.arousal == 0.4
    assert result.valence_arousal.arousal_basis == "gemini_context"


async def test_ser_alone_is_not_an_emotional_interpretation():
    engine = EmotionIntelligenceEngine()
    result = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="ser-only",
            transcript=TranscriptInput(text="Hmm.", language="en"),
            acoustic_observations=_good_acoustic(),
            ser_prediction=_ser_prediction("anger"),
        )
    )

    assert result.possible_state == "uncertain"
    assert result.interpretation_status == "insufficient"
    assert result.evidence.ser
    assert result.valence_arousal.valence is None
    assert result.valence_arousal.arousal is None


async def test_poor_audio_rejects_ser_and_does_not_create_neutral():
    requests: list[dict] = []

    async def interpret(request: str) -> GeminiEmotionInterpretation:
        requests.append(json.loads(request))
        return GeminiEmotionInterpretation()

    result = await EmotionIntelligenceEngine(analyze=interpret).evaluate(
        EmotionAnalysisInput(
            session_id="poor-audio",
            transcript=TranscriptInput(text="Hmm.", language="en"),
            acoustic_observations=_good_acoustic(quality="partial"),
            ser_prediction=_ser_prediction("anger"),
        )
    )

    ser_source = next(item for item in result.evidence_sources if item.source == "ser")
    assert ser_source.status == "rejected"
    assert result.evidence.ser == []
    assert result.possible_state == "uncertain"
    assert result.interpretation_status == "insufficient"
    assert requests[0]["ser_prediction"]["possible_state"] is None
    assert requests[0]["acoustic_summary"] is None


@pytest.mark.parametrize(
    ("text", "valence", "arousal"),
    [
        ("I feel happy today.", 0.65, None),
        ("I feel sad today.", -0.65, None),
        ("I feel fine today.", 0.0, None),
        ("I feel calm today.", None, 0.2),
        ("I feel energetic today.", None, 0.8),
        ("I feel excited today.", None, None),
    ],
)
async def test_valence_arousal_uses_only_explicitly_supported_dimensions(
    text: str, valence: float | None, arousal: float | None
):
    result = await EmotionIntelligenceEngine().evaluate(
        EmotionAnalysisInput(
            session_id=f"va-{text}",
            transcript=TranscriptInput(text=text, language="en"),
        )
    )
    assert result.valence_arousal.valence == valence
    assert result.valence_arousal.arousal == arousal


def test_valence_arousal_rejects_invalid_ranges_nonfinite_and_missing_basis():
    with pytest.raises(ValidationError):
        ValenceArousalObservation(valence=1.1, valence_basis="explicit_self_report")
    with pytest.raises(ValidationError):
        ValenceArousalObservation(arousal=float("nan"), arousal_basis="gemini_context")
    with pytest.raises(ValidationError):
        ValenceArousalObservation(valence=0.4)
    with pytest.raises(ValidationError):
        GeminiEmotionInterpretation(valence=0.4)
    with pytest.raises(ValidationError):
        GeminiEmotionInterpretation(confidence=float("nan"))
    with pytest.raises(ValidationError):
        GeminiEmotionInterpretation(confidence=1.1)
    with pytest.raises(ValidationError):
        GeminiEmotionInterpretation(
            arousal=1.1,
            arousal_basis="context",
        )
    with pytest.raises(ValidationError):
        PriorEmotionCue(
            possible_state="sadness",
            interpretation_status="tentative",
            age_seconds=120.1,
        )
    with pytest.raises(ValidationError):
        GeminiEmotionInterpretation(
            verbal_evidence=["x" * 241],
        )


def test_evidence_records_require_source_specific_confidence_metadata():
    with pytest.raises(ValidationError):
        EmotionEvidence(
            source="acoustic",
            status="available",
            quality="good",
            confidence=0.8,
        )
    with pytest.raises(ValidationError):
        EmotionEvidence(
            source="acoustic",
            status="available",
            quality="good",
            confidence=0.8,
            confidence_kind="model_score",
        )


def test_response_guidance_obeys_current_words_without_leaking_labels_or_scores():
    explicit = adapt_response_guidance(
        None, current_text="I feel sad because I failed my test."
    )
    uncertain = adapt_response_guidance(None, current_text="I don't know what's wrong.")
    correction = adapt_response_guidance(
        None, current_text="No, I'm not sad. I'm just tired."
    )
    frustration = adapt_response_guidance(
        EmotionCueObservation(
            possible_state="frustration",
            confidence=0.62,
            uncertainty="moderate",
            analysis_quality="usable",
            session_id="response",
        ),
        session_id="response",
    )
    excitement = adapt_response_guidance(
        EmotionCueObservation(
            possible_state="excitement",
            confidence=0.62,
            uncertainty="moderate",
            analysis_quality="usable",
            session_id="response",
        ),
        session_id="response",
    )
    no_evidence = adapt_response_guidance(None, current_text="Hello there.")

    assert "acknowledge" in explicit.lower()
    assert "do not name an emotion" in uncertain.lower()
    assert "correction" in correction.lower()
    assert "concise" in frustration.lower()
    assert "without exaggerating" in excitement.lower()
    assert no_evidence == ""
    for guidance in (explicit, uncertain, correction, frustration, excitement):
        assert "confidence" not in guidance.lower()
        assert "possible_state" not in guidance.lower()
        assert "sadness" not in guidance.lower()
        assert "frustration" not in guidance.lower()


async def test_vocal_activation_is_not_emotional_arousal():
    engine = EmotionIntelligenceEngine()
    baseline = _good_acoustic(rms=0.04, rate=120.0)
    for _ in range(3):
        await engine.evaluate(
            EmotionAnalysisInput(
                session_id="activation",
                transcript=TranscriptInput(text="We played outside."),
                acoustic_observations=baseline,
            )
        )
    result = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="activation",
            transcript=TranscriptInput(text="We played outside."),
            acoustic_observations=_good_acoustic(rms=0.10, rate=190.0),
        )
    )

    assert result.valence_arousal.vocal_activation == "higher_than_baseline"
    assert result.valence_arousal.arousal is None
    assert result.possible_state == "uncertain"
