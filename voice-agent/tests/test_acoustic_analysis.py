"""Deterministic tests for V3.1 acoustic analysis foundation."""

from __future__ import annotations

import asyncio
import json
import time

import numpy as np
import pytest
from pydantic import ValidationError

from apps.agent.emotion.acoustic_analyzer import (
    AcousticAnalyzer,
    AsyncAcousticProcessor,
    BoundedAudioBuffer,
)
from apps.agent.emotion.acoustic_config import AcousticConfig
from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.baseline_manager import AcousticBaselineManager
from apps.agent.mindcare_intelligence import MindCareVoiceIntelligence, VoiceTurn


def _sine_pcm16(
    freq_hz: float,
    duration_s: float,
    sample_rate: int = 16000,
    amplitude: float = 0.25,
    channels: int = 1,
) -> bytes:
    t = np.arange(int(duration_s * sample_rate), dtype=np.float32) / sample_rate
    wave = amplitude * np.sin(2.0 * np.pi * freq_hz * t)
    if channels > 1:
        wave = np.repeat(wave[:, None], channels, axis=1).reshape(-1)
    pcm = np.clip(wave * 32767.0, -32768, 32767).astype(np.int16)
    return pcm.tobytes()


def _silence_pcm16(duration_s: float, sample_rate: int = 16000) -> bytes:
    return np.zeros(int(duration_s * sample_rate), dtype=np.int16).tobytes()


# --- Audio validation ---


@pytest.mark.parametrize("sample_rate", [8000, 16000, 24000, 44100, 48000])
def test_valid_mono_supported_sample_rates(sample_rate: int):
    analyzer = AcousticAnalyzer()
    pcm = _sine_pcm16(220.0, 1.0, sample_rate=sample_rate)
    obs = analyzer.analyze(pcm, sample_rate)

    assert obs.analysis_quality == "good"
    assert obs.sample_rate == sample_rate
    assert 950.0 <= obs.duration_ms <= 1050.0
    assert obs.pitch_mean_hz is not None
    assert 210.0 <= obs.pitch_mean_hz <= 230.0


def test_stereo_downmix_works():
    analyzer = AcousticAnalyzer()
    pcm = _sine_pcm16(250.0, 0.8, sample_rate=48000, channels=2)
    obs = analyzer.analyze(pcm, 48000, num_channels=2)
    assert obs.analysis_quality == "good"
    assert obs.pitch_median_hz is not None
    assert 240.0 <= obs.pitch_median_hz <= 260.0


@pytest.mark.parametrize("bad_sr", [0, -16000, 12345, 96000])
def test_unsupported_sample_rate_returns_insufficient(bad_sr: int):
    analyzer = AcousticAnalyzer()
    pcm = _sine_pcm16(220.0, 0.5, sample_rate=16000)
    obs = analyzer.analyze(pcm, bad_sr)
    assert obs.analysis_quality == "insufficient"
    assert obs.pitch_mean_hz is None
    assert obs.rms_energy_mean is None


@pytest.mark.parametrize("empty_buf", [b"", bytearray(), np.array([], dtype=np.float32), None])
def test_empty_or_none_audio(empty_buf):
    analyzer = AcousticAnalyzer()
    obs = analyzer.analyze(empty_buf, 16000)
    assert obs.analysis_quality == "insufficient"
    assert obs.duration_ms == 0.0


def test_invalid_odd_bytes_and_non_finite_floats():
    analyzer = AcousticAnalyzer()
    assert analyzer.analyze(b"\x01", 16000).analysis_quality == "insufficient"

    arr = np.full(16000, np.nan, dtype=np.float32)
    arr[:100] = np.inf
    obs = analyzer.analyze(arr, 16000)
    assert obs.analysis_quality in ("partial", "insufficient")
    # Ensure JSON serializable with no NaN/Inf
    serialized = json.dumps(obs.model_dump())
    assert "NaN" not in serialized and "Infinity" not in serialized


def test_very_short_audio():
    analyzer = AcousticAnalyzer()
    pcm = _sine_pcm16(220.0, 0.05, sample_rate=16000)
    obs = analyzer.analyze(pcm, 16000)
    assert obs.analysis_quality == "insufficient"
    assert 45.0 <= obs.duration_ms <= 55.0
    assert obs.pitch_mean_hz is None


# --- Silence and noise ---


def test_complete_silence():
    analyzer = AcousticAnalyzer()
    obs = analyzer.analyze(_silence_pcm16(1.0), 16000)
    assert obs.analysis_quality == "partial"
    assert obs.speech_duration_ms == 0.0
    assert obs.silence_duration_ms == pytest.approx(1000.0, abs=10.0)
    assert obs.rms_energy_mean == 0.0
    assert obs.pitch_mean_hz is None
    assert obs.pause_count == 0


def test_very_quiet_audio():
    analyzer = AcousticAnalyzer()
    pcm = _sine_pcm16(220.0, 1.0, amplitude=0.001)
    obs = analyzer.analyze(pcm, 16000)
    assert obs.analysis_quality == "partial"
    assert obs.speech_duration_ms == 0.0
    assert obs.pitch_mean_hz is None


def test_background_white_noise_unvoiced():
    rng = np.random.default_rng(42)
    noise = (rng.normal(0.0, 0.08, size=16000)).astype(np.float32)
    analyzer = AcousticAnalyzer()
    obs = analyzer.analyze(noise, 16000)
    assert obs.rms_energy_mean is not None and obs.rms_energy_mean > 0.01
    # Unvoiced white noise should not yield a spurious pitch
    assert obs.pitch_mean_hz is None
    assert obs.analysis_quality == "partial"
    assert obs.speech_duration_ms == 0.0


def test_mixed_speech_and_pauses():
    analyzer = AcousticAnalyzer()
    seg1 = _sine_pcm16(210.0, 0.5)
    pause1 = _silence_pcm16(0.3)
    seg2 = _sine_pcm16(260.0, 0.5)
    pause2 = _silence_pcm16(0.6)
    seg3 = _sine_pcm16(230.0, 0.5)
    obs = analyzer.analyze(seg1 + pause1 + seg2 + pause2 + seg3, 16000)

    assert obs.analysis_quality == "good"
    assert obs.pause_count == 2
    assert obs.longest_pause_duration_ms is not None and obs.longest_pause_duration_ms >= 500.0
    assert obs.average_pause_duration_ms is not None and obs.average_pause_duration_ms >= 350.0
    assert obs.pitch_range_hz is not None and obs.pitch_range_hz >= 30.0


# --- Feature extraction & output contract ---


def test_pitch_outlier_rejection():
    analyzer = AcousticAnalyzer()
    # 40 Hz (below 75 Hz) and 800 Hz (above 550 Hz) should be rejected
    assert analyzer.analyze(_sine_pcm16(40.0, 1.0), 16000).pitch_mean_hz is None
    assert analyzer.analyze(_sine_pcm16(800.0, 1.0), 16000).pitch_mean_hz is None


def test_speaking_rate_only_when_word_count_available():
    analyzer = AcousticAnalyzer()
    pcm = _sine_pcm16(220.0, 2.0)
    obs_no_words = analyzer.analyze(pcm, 16000)
    assert obs_no_words.speaking_rate_wpm is None

    obs_with_words = analyzer.analyze(pcm, 16000, word_count=6)
    assert obs_with_words.speaking_rate_wpm is not None
    assert 160.0 <= obs_with_words.speaking_rate_wpm <= 200.0


def test_output_contract_and_no_emotion_fields():
    obs = AcousticAnalyzer().analyze(_sine_pcm16(220.0, 1.0), 16000)
    data = obs.model_dump()
    assert data["schema_version"] == "1.0"
    assert data["feature_version"] == "2.0"
    assert data["analysis_type"] == "acoustic_observation"
    for forbidden in ("emotion", "mood", "transcript", "sad", "happy", "angry", "anxious"):
        assert forbidden not in data
    json.dumps(data)


def test_spectral_mfcc_energy_and_pause_summaries():
    analyzer = AcousticAnalyzer()
    pcm = (
        _sine_pcm16(220.0, 0.5)
        + _silence_pcm16(0.3)
        + _sine_pcm16(260.0, 0.5)
        + _silence_pcm16(0.6)
        + _sine_pcm16(230.0, 0.5)
    )
    obs = analyzer.analyze(pcm, 16000)

    assert obs.analysis_quality == "good"
    assert len(obs.mfcc_mean or []) == 8
    assert len(obs.mfcc_std or []) == 8
    assert obs.spectral_centroid_hz is not None
    assert obs.spectral_bandwidth_hz is not None
    assert obs.spectral_rolloff_hz is not None
    assert obs.spectral_flux is not None
    assert obs.zero_crossing_rate is not None
    assert obs.speech_rms_energy_median is not None
    assert obs.pause_duration_p50_ms is not None
    assert obs.pause_duration_p90_ms is not None
    assert all(np.isfinite(value) for value in (obs.mfcc_mean or []) + (obs.mfcc_std or []))


def test_clipped_and_malformed_audio_are_not_good_quality():
    analyzer = AcousticAnalyzer()
    clipped = analyzer.analyze(_sine_pcm16(220.0, 1.0, amplitude=1.5), 16000)
    assert clipped.analysis_quality == "partial"
    assert clipped.clipped_sample_ratio is not None
    assert clipped.clipped_sample_ratio > 0.01
    assert "clipping" in clipped.quality_reasons
    assert analyzer.analyze(b"\x00\x01\x02", 16000).analysis_quality == "insufficient"


def test_observation_rejects_out_of_range_ratios():
    with pytest.raises(ValidationError):
        AcousticObservation(voiced_frame_ratio=1.1)
    with pytest.raises(ValidationError):
        AcousticObservation(mfcc_mean=[0.1, 0.2], mfcc_std=[0.1])


def test_baseline_requires_multiple_good_observations_and_rejects_outliers():
    manager = AcousticBaselineManager()

    def observation(energy: float, quality: str = "good") -> AcousticObservation:
        return AcousticObservation(
            speech_duration_ms=1000.0,
            rms_energy_mean=energy,
            pitch_median_hz=220.0,
            pitch_std_hz=18.0,
            analysis_quality=quality,
        )

    for _ in range(2):
        manager.record("session-a", observation(0.04))
    assert manager.get_baseline("session-a") is None

    manager.record("session-a", observation(0.04))
    baseline = manager.get_baseline("session-a")
    assert baseline is not None and baseline.scope == "session"
    assert baseline.sample_count == 3

    assert manager.record("session-a", observation(0.5)) is False
    assert manager.record("session-a", observation(0.04, "partial")) is False
    assert manager.get_baseline("session-a").observation.rms_energy_mean == pytest.approx(0.04)


def test_personalized_baseline_is_identity_isolated_and_expires():
    manager = AcousticBaselineManager(personalized_ttl_s=20, session_ttl_s=5)
    obs = AcousticObservation(
        speech_duration_ms=1000.0,
        rms_energy_mean=0.04,
        analysis_quality="good",
    )
    for _ in range(3):
        manager.record(
            "session-a", obs, user_id="tenant-a", child_profile_id=12, now=0.0
        )

    cross_session = manager.get_baseline(
        "session-b", user_id="tenant-a", child_profile_id=12, now=1.0
    )
    assert cross_session is not None and cross_session.scope == "personalized"
    assert manager.get_baseline(
        "session-b", user_id="tenant-b", child_profile_id=12, now=1.0
    ) is None
    assert manager.get_baseline(
        "session-a", user_id="tenant-a", child_profile_id=12, now=30.0
    ) is None


def test_baseline_updates_gradually_and_can_be_reset():
    manager = AcousticBaselineManager()

    def observation(energy: float) -> AcousticObservation:
        return AcousticObservation(
            speech_duration_ms=1000.0,
            rms_energy_mean=energy,
            analysis_quality="good",
        )

    for _ in range(3):
        manager.record("session-a", observation(0.04))
    for _ in range(15):
        manager.record("session-a", observation(0.05))
    baseline = manager.get_baseline("session-a")
    assert baseline is not None
    assert baseline.observation.rms_energy_mean == pytest.approx(0.05)

    manager.reset_session("session-a")
    assert manager.get_baseline("session-a") is None


# --- Reliability & async processor ---


def test_analyzer_exception_handling(monkeypatch):
    analyzer = AcousticAnalyzer()
    monkeypatch.setattr(
        analyzer, "_analyze_impl", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    obs = analyzer.analyze(_sine_pcm16(220.0, 1.0), 16000)
    assert obs.analysis_quality == "insufficient"


async def test_async_processor_dedup_bounded_and_close():
    seen: list[tuple[str, AcousticObservation]] = []
    cfg = AcousticConfig(max_queue_size=2)
    proc = AsyncAcousticProcessor(
        analyzer=AcousticAnalyzer(cfg),
        on_observation=lambda tid, obs: seen.append((tid, obs)),
    )
    proc.start()

    pcm = _sine_pcm16(220.0, 0.5)
    assert proc.submit("t1", pcm, 16000) is True
    # Duplicate turn_id rejected
    assert proc.submit("t1", pcm, 16000) is False

    # Flood queue beyond max_queue_size=2
    for i in range(5):
        proc.submit(f"flood-{i}", pcm, 16000)

    await proc.close(timeout=2.0)
    assert proc.processed_count >= 1
    assert proc.dropped_count >= 1
    assert len(seen) == proc.processed_count


async def test_async_processor_timeout():
    class _SlowAnalyzer(AcousticAnalyzer):
        def analyze(self, *args, **kwargs) -> AcousticObservation:
            time.sleep(0.15)
            return AcousticObservation(analysis_quality="good")

    cfg = AcousticConfig(analysis_timeout_s=0.02)
    proc = AsyncAcousticProcessor(analyzer=_SlowAnalyzer(cfg))
    proc.start()
    proc.submit("slow-1", _sine_pcm16(220.0, 0.5), 16000)
    await asyncio.sleep(0.08)
    await proc.close(timeout=0.5)
    assert proc.timeout_count == 1
    assert proc.latest_observation is None


async def test_acoustic_observation_is_matched_to_its_turn():
    intel = MindCareVoiceIntelligence(
        analyze=None, api_client=None, session_id="s1", mode="child_buddy"
    )
    stale = AcousticObservation(rms_energy_mean=0.02, analysis_quality="good")
    current = AcousticObservation(rms_energy_mean=0.08, analysis_quality="good")
    intel.record_acoustic_observation("previous-turn", stale)

    async def record_current() -> None:
        await asyncio.sleep(0.01)
        intel.record_acoustic_observation("current-turn", current)

    recorder = asyncio.create_task(record_current())
    matched = await intel._acoustic_observation_for_turn(
        VoiceTurn("current-turn", "Hello", "", acoustic_pending=True)
    )
    await recorder
    assert matched == current


async def test_concurrent_sessions():
    pcm = _sine_pcm16(240.0, 0.5)
    procs = [AsyncAcousticProcessor() for _ in range(4)]
    for p in procs:
        p.start()
        p.submit("turn-1", pcm, 16000)

    await asyncio.gather(*(p.close(timeout=2.0) for p in procs))
    for p in procs:
        assert p.processed_count == 1
        assert p.latest_observation is not None
        assert p.latest_observation.analysis_quality == "good"


def test_bounded_audio_buffer_caps_duration():
    buf = BoundedAudioBuffer(max_duration_ms=500.0)
    chunk = _sine_pcm16(220.0, 0.3, sample_rate=16000)
    buf.append(chunk, 16000)
    buf.append(chunk, 16000)
    buf.append(chunk, 16000)
    # 0.9s pushed into 0.5s buffer -> capped at <= 0.5s (8000 samples)
    assert buf.total_samples <= 8000
    data, sr, ch = buf.take_bytes()
    assert len(data) > 0 and sr == 16000 and ch == 1
    assert buf.total_samples == 0


def test_intelligence_keeps_acoustic_observation_transient_only():
    intel = MindCareVoiceIntelligence(analyze=None, api_client=None, session_id="s1", mode="child_buddy")
    obs = AcousticAnalyzer().analyze(_sine_pcm16(220.0, 0.5), 16000)
    intel.record_acoustic_observation("turn-1", obs)

    assert intel.latest_acoustic_observation == obs
    assert intel.guidance() == ""
    assert "acoustic" not in intel.snapshot()
