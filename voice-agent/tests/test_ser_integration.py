import asyncio
import time

import numpy as np
import pytest
from pydantic import ValidationError

from apps.agent.emotion.acoustic_analyzer import AcousticAnalyzer, AsyncAcousticProcessor
from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.emotion_engine import EmotionIntelligenceEngine
from apps.agent.emotion.emotion_models import EmotionAnalysisInput, TranscriptInput
from apps.agent.emotion.ser_config import SERConfig
from apps.agent.emotion.ser_models import SERPrediction
from apps.agent.emotion.speech_emotion_provider import TransformersSpeechEmotionProvider
from packages.core.config import Settings


def _speech_pcm16(duration_seconds: float = 1.5, sample_rate: int = 16000) -> bytes:
    samples = np.arange(int(duration_seconds * sample_rate), dtype=np.float32)
    samples = 0.2 * np.sin(2 * np.pi * 220 * samples / sample_rate)
    return (samples * 32767).astype(np.int16).tobytes()


def _prediction(emotion: str = "anger", confidence: float = 0.9) -> SERPrediction:
    remainder = (1.0 - confidence) / 3.0
    probabilities = {
        "neutral": remainder,
        "happiness": remainder,
        "anger": confidence,
        "sadness": remainder,
    }
    return SERPrediction(
        emotion=emotion,
        confidence=confidence,
        probabilities=probabilities,
        quality="good",
        uncertain=False,
    )


def _good_acoustic() -> AcousticObservation:
    return AcousticObservation(
        duration_ms=2200.0,
        speech_duration_ms=1900.0,
        rms_energy_mean=0.04,
        pitch_std_hz=18.0,
        analysis_quality="good",
    )


def test_ser_prediction_validates_probability_shape():
    assert _prediction().emotion == "anger"
    with pytest.raises(ValidationError):
        SERPrediction(
            emotion="anger",
            confidence=0.9,
            probabilities={"anger": 0.9},
            quality="good",
        )


def test_ser_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("SER_ENABLED", raising=False)
    assert Settings(_env_file=None).ser_enabled is False


async def test_async_acoustic_processor_uses_ser_only_for_good_english_audio():
    class _Provider:
        config = SERConfig()

        def __init__(self):
            self.calls = []

        async def warm_up(self):
            return None

        async def predict(self, audio, sample_rate, num_channels=1, language="en"):
            self.calls.append((sample_rate, language))
            return _prediction()

    observations = []
    predictions = []
    provider = _Provider()
    processor = AsyncAcousticProcessor(
        on_observation=lambda turn_id, obs: observations.append((turn_id, obs)),
        ser_provider=provider,
        on_ser_prediction=lambda turn_id, result: predictions.append((turn_id, result)),
    )
    processor.start()
    assert processor.submit("turn-en", _speech_pcm16(), 16000, language="english")
    await processor.close(timeout=3.0)

    assert observations[0][1].analysis_quality == "good"
    assert provider.calls == [(16000, "english")]
    assert predictions[0][0] == "turn-en"
    assert predictions[0][1].emotion == "anger"


async def test_async_acoustic_processor_skips_ser_for_partial_audio():
    class _PartialAnalyzer(AcousticAnalyzer):
        def analyze(self, *args, **kwargs):
            return AcousticObservation(analysis_quality="partial")

    class _Provider:
        config = SERConfig()

        async def warm_up(self):
            return None

        async def predict(self, *args, **kwargs):
            raise AssertionError("SER must not run on partial-quality audio")

    predictions = []
    processor = AsyncAcousticProcessor(
        analyzer=_PartialAnalyzer(),
        ser_provider=_Provider(),
        on_ser_prediction=lambda turn_id, result: predictions.append(result),
    )
    processor.start()
    processor.submit("turn-partial", _speech_pcm16(), 16000)
    await processor.close(timeout=3.0)

    assert predictions[0].quality == "partial"
    assert predictions[0].unavailable_reason == "audio_quality"


async def test_async_acoustic_processor_converts_provider_errors_to_unavailable():
    class _Provider:
        config = SERConfig()

        async def warm_up(self):
            return None

        async def predict(self, *args, **kwargs):
            raise RuntimeError("model failed")

    predictions = []
    processor = AsyncAcousticProcessor(
        ser_provider=_Provider(),
        on_ser_prediction=lambda turn_id, result: predictions.append(result),
    )
    processor.start()
    processor.submit("turn-error", _speech_pcm16(), 16000)
    await processor.close(timeout=3.0)

    assert predictions[0].unavailable_reason == "inference_failed"


async def test_local_provider_skips_non_english_before_loading_optional_dependencies():
    provider = TransformersSpeechEmotionProvider(SERConfig())
    prediction = await provider.predict(_speech_pcm16(), 16000, language="hindi")

    assert prediction.unavailable_reason == "unsupported_language"


async def test_local_provider_timeout_is_bounded(monkeypatch):
    provider = TransformersSpeechEmotionProvider(SERConfig(timeout_seconds=0.01))

    def slow_prediction(*args, **kwargs):
        time.sleep(0.08)
        return _prediction()

    monkeypatch.setattr(provider, "_predict_sync", slow_prediction)
    prediction = await provider.predict(_speech_pcm16(), 16000)
    await asyncio.sleep(0.1)

    assert prediction.unavailable_reason == "timeout"


async def test_ser_is_tentative_and_cannot_override_child_self_report():
    engine = EmotionIntelligenceEngine()
    tentative = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="Hmm.", language="en"),
            acoustic_observations=_good_acoustic(),
            ser_prediction=_prediction(),
        )
    )
    assert tentative.possible_state == "uncertain"
    assert tentative.confidence <= 0.45
    assert tentative.evidence_strength == "weak"
    assert tentative.uncertainty == "high"
    assert tentative.interpretation_status == "insufficient"
    assert tentative.evidence.ser

    self_report = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="I feel happy today.", language="en"),
            acoustic_observations=_good_acoustic(),
            ser_prediction=_prediction(),
        )
    )
    assert self_report.possible_state == "happiness"
    assert self_report.confidence < 0.62
    assert self_report.conflicting_evidence

    sadness_report = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="I am sad.", language="en"),
            acoustic_observations=_good_acoustic(),
            ser_prediction=_prediction(),
        )
    )
    assert sadness_report.possible_state == "sadness"
    assert sadness_report.conflicting_evidence


async def test_ser_does_not_override_corrections_or_non_english_turns():
    engine = EmotionIntelligenceEngine()
    correction = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="No, I am not angry.", language="en"),
            acoustic_observations=_good_acoustic(),
            ser_prediction=_prediction(),
        )
    )
    assert correction.possible_state == "uncertain"
    assert correction.child_correction is True
    assert correction.evidence.ser == []

    non_english = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="Hmm.", language="hindi"),
            acoustic_observations=_good_acoustic(),
            ser_prediction=_prediction(),
        )
    )
    assert non_english.possible_state == "uncertain"
    assert non_english.evidence.ser == []


async def test_ser_conflict_with_gemini_reduces_certainty():
    async def interpret(_text):
        from apps.agent.emotion.emotion_models import GeminiEmotionInterpretation

        return GeminiEmotionInterpretation(
            possible_state="sadness",
            confidence=0.8,
            verbal_evidence=["The child described a difficult day."],
        )

    engine = EmotionIntelligenceEngine(analyze=interpret)
    cue = await engine.evaluate(
        EmotionAnalysisInput(
            session_id="s1",
            transcript=TranscriptInput(text="I had a tough day.", language="en"),
            acoustic_observations=_good_acoustic(),
            ser_prediction=_prediction("anger", 0.9),
        )
    )
    assert cue.possible_state == "uncertain"
    assert cue.confidence <= 0.45
    assert cue.conflicting_evidence
