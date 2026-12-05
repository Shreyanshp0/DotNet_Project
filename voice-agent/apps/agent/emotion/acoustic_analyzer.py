"""Lightweight NumPy-based acoustic feature extractor and bounded async processor."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from inspect import isawaitable
from typing import TYPE_CHECKING, Any

import numpy as np

from apps.agent.emotion.acoustic_config import AcousticConfig
from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.ser_config import SERConfig
from apps.agent.emotion.ser_models import (
    SERPrediction,
    SERQuality,
    SERUnavailableReason,
)

if TYPE_CHECKING:
    from apps.agent.emotion.speech_emotion_provider import SpeechEmotionProvider

logger = logging.getLogger("mindcare-acoustic")


class BoundedAudioBuffer:
    """Bounded per-turn audio accumulator that never grows past max_buffer_duration_ms."""

    def __init__(self, max_duration_ms: float = 30000.0) -> None:
        self._max_duration_ms = max_duration_ms
        self._chunks: deque[bytes] = deque()
        self._total_samples = 0
        self._sample_rate: int | None = None
        self._num_channels: int = 1

    @property
    def sample_rate(self) -> int | None:
        return self._sample_rate

    @property
    def num_channels(self) -> int:
        return self._num_channels

    @property
    def total_samples(self) -> int:
        return self._total_samples

    def append(self, pcm_bytes: bytes, sample_rate: int, num_channels: int = 1) -> None:
        if not pcm_bytes or sample_rate <= 0 or not 1 <= num_channels <= 8:
            return
        if self._sample_rate is not None and (
            sample_rate != self._sample_rate or num_channels != self._num_channels
        ):
            # Reset buffer if stream format changes mid-turn.
            self.clear()
        self._sample_rate = sample_rate
        self._num_channels = num_channels

        bytes_per_sample_frame = 2 * num_channels
        if len(pcm_bytes) % bytes_per_sample_frame:
            self.clear()
            return
        samples = len(pcm_bytes) // bytes_per_sample_frame
        if samples <= 0:
            return

        max_samples = int((self._max_duration_ms / 1000.0) * sample_rate)
        if samples > max_samples:
            pcm_bytes = pcm_bytes[-max_samples * bytes_per_sample_frame :]
            samples = max_samples
        self._chunks.append(pcm_bytes)
        self._total_samples += samples

        while self._total_samples > max_samples and self._chunks:
            dropped = self._chunks.popleft()
            self._total_samples -= len(dropped) // bytes_per_sample_frame

    def take_bytes(self) -> tuple[bytes, int, int]:
        """Return accumulated PCM bytes, sample_rate, num_channels and reset the buffer."""
        data = b"".join(self._chunks)
        sr = self._sample_rate or 16000
        ch = self._num_channels
        self.clear()
        return data, sr, ch

    def clear(self) -> None:
        self._chunks.clear()
        self._total_samples = 0
        self._sample_rate = None
        self._num_channels = 1


class AcousticAnalyzer:
    """Extracts objective acoustic observations from PCM or float audio."""

    def __init__(self, config: AcousticConfig | None = None) -> None:
        self._cfg = config or AcousticConfig()

    @property
    def config(self) -> AcousticConfig:
        return self._cfg

    def analyze(
        self,
        audio: bytes | bytearray | memoryview | np.ndarray | None,
        sample_rate: int,
        *,
        num_channels: int = 1,
        word_count: int | None = None,
    ) -> AcousticObservation:
        """Analyze an audio buffer safely, never raising into the caller."""
        try:
            return self._analyze_impl(
                audio, sample_rate, num_channels=num_channels, word_count=word_count
            )
        except Exception as error:
            logger.warning("acoustic analysis failed safely: %s", type(error).__name__)
            sr = sample_rate if sample_rate > 0 else self._cfg.analysis_sample_rate
            return AcousticObservation(analysis_quality="insufficient", sample_rate=sr)

    def _analyze_impl(
        self,
        audio: bytes | bytearray | memoryview | np.ndarray | None,
        sample_rate: int,
        *,
        num_channels: int,
        word_count: int | None,
    ) -> AcousticObservation:
        if sample_rate not in self._cfg.supported_sample_rates or not 1 <= num_channels <= 8:
            return AcousticObservation(
                analysis_quality="insufficient",
                sample_rate=sample_rate if sample_rate > 0 else self._cfg.analysis_sample_rate,
            )

        max_samples = int((self._cfg.max_buffer_duration_ms / 1000.0) * sample_rate)
        if isinstance(audio, (bytes, bytearray, memoryview)):
            if len(audio) % (2 * num_channels) or len(audio) // (2 * num_channels) > max_samples:
                return AcousticObservation(analysis_quality="insufficient", sample_rate=sample_rate)
        elif isinstance(audio, np.ndarray) and audio.size // num_channels > max_samples:
            return AcousticObservation(analysis_quality="insufficient", sample_rate=sample_rate)

        samples = self._to_mono_float32(audio, num_channels)
        if samples is None or samples.size == 0:
            return AcousticObservation(analysis_quality="insufficient", sample_rate=sample_rate)

        duration_ms = (samples.size / sample_rate) * 1000.0
        if duration_ms < self._cfg.min_audio_duration_ms:
            return AcousticObservation(
                duration_ms=round(duration_ms, 2),
                analysis_quality="insufficient",
                sample_rate=sample_rate,
            )

        # Resample to internal analysis rate (16 kHz) without mutating caller data.
        target_sr = self._cfg.analysis_sample_rate
        if sample_rate != target_sr:
            samples = self._resample(samples, sample_rate, target_sr)

        frame_len = max(1, int((self._cfg.frame_length_ms / 1000.0) * target_sr))
        hop_len = max(1, int((self._cfg.frame_hop_ms / 1000.0) * target_sr))

        if samples.size < frame_len:
            return AcousticObservation(
                duration_ms=round(duration_ms, 2),
                analysis_quality="insufficient",
                sample_rate=sample_rate,
            )

        frames = self._frame_signal(samples, frame_len, hop_len)
        rms_per_frame = np.sqrt(np.mean(frames * frames, axis=1))
        rms_mean = float(np.mean(rms_per_frame))
        rms_var = float(np.var(rms_per_frame))

        median_rms = float(np.median(rms_per_frame))
        low_rms = float(np.percentile(rms_per_frame, 20))
        vad_threshold = self._cfg.silence_rms_threshold
        if median_rms > 0.0 and low_rms < median_rms * 0.7:
            vad_threshold = min(
                max(vad_threshold, low_rms * self._cfg.vad_noise_multiplier),
                median_rms * 0.8,
            )
        active_mask = rms_per_frame >= vad_threshold
        active_count = int(np.sum(active_mask))
        total_frames = int(rms_per_frame.size)

        pitches = self._extract_pitch_frames(frames, active_mask, target_sr)
        voiced_ratio = float(len(pitches) / total_frames) if total_frames > 0 else 0.0
        candidate_voiced_ratio = float(len(pitches) / active_count) if active_count else 0.0
        frame_zero_crossings = (
            np.count_nonzero(np.diff(np.signbit(frames), axis=1), axis=1)
            / max(1, frame_len - 1)
        )
        zero_crossings = (
            float(np.mean(frame_zero_crossings[active_mask])) if active_count else 0.0
        )
        if active_count and zero_crossings > 0.35 and candidate_voiced_ratio < 0.05:
            active_mask[:] = False
            active_count = 0
            pitches = []
            voiced_ratio = 0.0

        speech_duration_ms = min(duration_ms, active_count * self._cfg.frame_hop_ms)
        silence_duration_ms = max(0.0, duration_ms - speech_duration_ms)
        pause_durations = self._pause_durations(active_mask)
        pause_count = len(pause_durations)
        avg_pause_ms = (
            round(float(np.mean(pause_durations)), 2) if pause_durations else None
        )
        longest_pause_ms = round(max(pause_durations), 2) if pause_durations else None
        pause_p50_ms = (
            round(float(np.percentile(pause_durations, 50)), 2) if pause_durations else None
        )
        pause_p90_ms = (
            round(float(np.percentile(pause_durations, 90)), 2) if pause_durations else None
        )

        pitch_mean = pitch_median = pitch_std = pitch_range = None
        if len(pitches) >= 2:
            arr = np.asarray(pitches, dtype=np.float64)
            pitch_mean = round(float(np.mean(arr)), 2)
            pitch_median = round(float(np.median(arr)), 2)
            pitch_std = round(float(np.std(arr)), 2)
            pitch_range = round(float(np.max(arr) - np.min(arr)), 2)

        speaking_rate_wpm: float | None = None
        if (
            word_count is not None
            and word_count > 0
            and speech_duration_ms >= self._cfg.min_audio_duration_ms
        ):
            speaking_rate_wpm = round(word_count / (speech_duration_ms / 60000.0), 1)

        speech_rms = rms_per_frame[active_mask]
        if speech_rms.size:
            speech_rms_median = float(np.median(speech_rms))
            speech_rms_mad = float(np.median(np.abs(speech_rms - speech_rms_median)))
            speech_rms_p90 = float(np.percentile(speech_rms, 90))
        else:
            speech_rms_median = speech_rms_mad = speech_rms_p90 = None

        spectral = self._extract_spectral_features(frames, active_mask, target_sr)
        clipped_ratio = float(np.mean(np.abs(samples) >= 0.999))
        quality_reasons: list[str] = []
        if active_count == 0:
            quality_reasons.append("no_reliable_speech_activity")
        if candidate_voiced_ratio < self._cfg.min_voiced_frame_ratio:
            quality_reasons.append("unreliable_pitch")
        if clipped_ratio > self._cfg.max_clipped_sample_ratio:
            quality_reasons.append("clipping")
        quality = (
            "good"
            if pitch_mean is not None
            and candidate_voiced_ratio >= self._cfg.min_voiced_frame_ratio
            and clipped_ratio <= self._cfg.max_clipped_sample_ratio
            else "partial"
        )

        return AcousticObservation(
            duration_ms=round(duration_ms, 2),
            speech_duration_ms=round(speech_duration_ms, 2),
            silence_duration_ms=round(silence_duration_ms, 2),
            speaking_rate_wpm=speaking_rate_wpm,
            rms_energy_mean=round(rms_mean, 6),
            rms_energy_variance=round(rms_var, 6),
            pitch_mean_hz=pitch_mean,
            pitch_median_hz=pitch_median,
            pitch_std_hz=pitch_std,
            pitch_range_hz=pitch_range,
            voiced_frame_ratio=round(voiced_ratio, 4),
            speech_rms_energy_median=(
                round(speech_rms_median, 6) if speech_rms_median is not None else None
            ),
            speech_rms_energy_mad=(
                round(speech_rms_mad, 6) if speech_rms_mad is not None else None
            ),
            speech_rms_energy_p90=(
                round(speech_rms_p90, 6) if speech_rms_p90 is not None else None
            ),
            spectral_centroid_hz=spectral["spectral_centroid_hz"],
            spectral_bandwidth_hz=spectral["spectral_bandwidth_hz"],
            spectral_rolloff_hz=spectral["spectral_rolloff_hz"],
            spectral_flux=spectral["spectral_flux"],
            zero_crossing_rate=spectral["zero_crossing_rate"],
            mfcc_mean=spectral["mfcc_mean"],
            mfcc_std=spectral["mfcc_std"],
            clipped_sample_ratio=round(clipped_ratio, 5),
            pause_count=pause_count,
            average_pause_duration_ms=avg_pause_ms,
            longest_pause_duration_ms=longest_pause_ms,
            pause_duration_p50_ms=pause_p50_ms,
            pause_duration_p90_ms=pause_p90_ms,
            quality_reasons=quality_reasons,
            analysis_quality=quality,  # type: ignore[arg-type]
            sample_rate=sample_rate,
            feature_version="2.0",
        )

    @staticmethod
    def _to_mono_float32(
        audio: bytes | bytearray | memoryview | np.ndarray | None,
        num_channels: int,
    ) -> np.ndarray | None:
        if audio is None:
            return None
        if isinstance(audio, (bytes, bytearray, memoryview)):
            raw = bytes(audio)
            if len(raw) % (2 * num_channels):
                return None
            if not raw:
                return None
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif isinstance(audio, np.ndarray):
            if audio.size == 0 or audio.ndim > 2:
                return None
            if np.issubdtype(audio.dtype, np.integer):
                if audio.dtype != np.int16:
                    return None
                arr = audio.astype(np.float32) / 32768.0
            else:
                arr = audio.astype(np.float32, copy=True)
            if not np.all(np.isfinite(arr)):
                return None
        else:
            return None

        if num_channels > 1:
            if arr.ndim == 1:
                if arr.size % num_channels:
                    return None
                arr = arr.reshape(-1, num_channels).mean(axis=1)
            else:
                if arr.shape[-1] != num_channels:
                    return None
                arr = arr.mean(axis=1)
        elif arr.ndim > 1:
            if arr.shape[-1] != 1:
                return None
            arr = arr[:, 0]
        return np.clip(arr, -1.0, 1.0)

    @staticmethod
    def _resample(samples: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
        if src_sr == dst_sr or samples.size == 0:
            return samples
        # Anti-alias box filter when downsampling before linear interpolation.
        if src_sr > dst_sr:
            ratio = int(round(src_sr / dst_sr))
            if ratio > 1 and samples.size >= ratio:
                usable = samples.size - (samples.size % ratio)
                if src_sr % dst_sr == 0:
                    return samples[:usable].reshape(-1, ratio).mean(axis=1).astype(np.float32)
        dst_len = max(1, int(round(samples.size * dst_sr / src_sr)))
        x_old = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
        return np.interp(x_new, x_old, samples).astype(np.float32)

    @staticmethod
    def _frame_signal(samples: np.ndarray, frame_len: int, hop_len: int) -> np.ndarray:
        num_frames = 1 + (samples.size - frame_len) // hop_len
        strides = (samples.strides[0] * hop_len, samples.strides[0])
        return np.lib.stride_tricks.as_strided(
            samples, shape=(num_frames, frame_len), strides=strides
        ).copy()

    def _pause_durations(self, active_mask: np.ndarray) -> list[float]:
        """Return interior silent gaps >= min_pause_duration_ms."""
        active_indices = np.flatnonzero(active_mask)
        if active_indices.size < 2:
            return []

        first_speech = int(active_indices[0])
        last_speech = int(active_indices[-1])
        interior = active_mask[first_speech : last_speech + 1]

        pauses_ms: list[float] = []
        silent_run = 0
        for is_active in interior:
            if not is_active:
                silent_run += 1
            else:
                if silent_run > 0:
                    dur = silent_run * self._cfg.frame_hop_ms
                    if dur >= self._cfg.min_pause_duration_ms:
                        pauses_ms.append(dur)
                    silent_run = 0

        return pauses_ms

    def _extract_spectral_features(
        self, frames: np.ndarray, active_mask: np.ndarray, sample_rate: int
    ) -> dict[str, float | list[float] | None]:
        if not np.any(active_mask):
            return {
                "spectral_centroid_hz": None,
                "spectral_bandwidth_hz": None,
                "spectral_rolloff_hz": None,
                "spectral_flux": None,
                "zero_crossing_rate": None,
                "mfcc_mean": None,
                "mfcc_std": None,
            }

        active_frames = frames[active_mask]
        window = np.hanning(frames.shape[1]).astype(np.float32)
        n_fft = 1 << (frames.shape[1] - 1).bit_length()
        magnitude = np.abs(np.fft.rfft(active_frames * window, n=n_fft, axis=1))
        frequencies = np.fft.rfftfreq(n_fft, 1.0 / sample_rate)
        magnitude_sum = np.maximum(np.sum(magnitude, axis=1), 1e-12)
        centroids = np.sum(magnitude * frequencies, axis=1) / magnitude_sum
        bandwidths = np.sqrt(
            np.sum(magnitude * (frequencies[None, :] - centroids[:, None]) ** 2, axis=1)
            / magnitude_sum
        )
        cumulative = np.cumsum(magnitude, axis=1)
        rolloff_idx = np.argmax(
            cumulative >= self._cfg.spectral_rolloff_ratio * magnitude_sum[:, None], axis=1
        )

        normalized = magnitude / magnitude_sum[:, None]
        if normalized.shape[0] > 1:
            flux = np.sqrt(np.mean(np.maximum(np.diff(normalized, axis=0), 0.0) ** 2, axis=1))
            mean_flux = float(np.mean(flux))
        else:
            mean_flux = 0.0

        mel_filters = self._mel_filterbank(
            sample_rate,
            frames.shape[1],
            self._cfg.mel_filter_count,
        )
        log_mel = np.log(np.maximum((magnitude**2) @ mel_filters.T, 1e-10))
        n_mels = log_mel.shape[1]
        coefficient = np.arange(self._cfg.mfcc_count)[:, None]
        band = np.arange(n_mels)[None, :]
        dct = np.cos(np.pi / n_mels * (band + 0.5) * coefficient).astype(np.float32)
        dct[0] *= np.sqrt(1.0 / n_mels)
        if self._cfg.mfcc_count > 1:
            dct[1:] *= np.sqrt(2.0 / n_mels)
        mfcc = log_mel @ dct.T

        zcr = np.count_nonzero(np.diff(np.signbit(active_frames), axis=1), axis=1) / max(
            1, active_frames.shape[1] - 1
        )
        return {
            "spectral_centroid_hz": round(float(np.mean(centroids)), 2),
            "spectral_bandwidth_hz": round(float(np.mean(bandwidths)), 2),
            "spectral_rolloff_hz": round(float(np.mean(frequencies[rolloff_idx])), 2),
            "spectral_flux": round(mean_flux, 6),
            "zero_crossing_rate": round(float(np.mean(zcr)), 5),
            "mfcc_mean": np.mean(mfcc, axis=0).round(5).tolist(),
            "mfcc_std": np.std(mfcc, axis=0).round(5).tolist(),
        }

    @staticmethod
    def _mel_filterbank(sample_rate: int, frame_length: int, count: int) -> np.ndarray:
        n_fft = 1 << (frame_length - 1).bit_length()
        max_mel = 2595.0 * np.log10(1.0 + (sample_rate / 2.0) / 700.0)
        mel_points = np.linspace(0.0, max_mel, count + 2)
        hz_points = 700.0 * (10.0 ** (mel_points / 2595.0) - 1.0)
        bins = np.floor((n_fft + 1) * hz_points / sample_rate).astype(int)
        bank = np.zeros((count, n_fft // 2 + 1), dtype=np.float32)
        for index in range(count):
            left, center, right = bins[index : index + 3]
            if center > left:
                bank[index, left:center] = np.arange(left, center) - left
                bank[index, left:center] /= center - left
            if right > center:
                bank[index, center:right] = right - np.arange(center, right)
                bank[index, center:right] /= right - center
        return bank

    def _extract_pitch_frames(
        self, frames: np.ndarray, active_mask: np.ndarray, sample_rate: int
    ) -> list[float]:
        # Search down to 1200 Hz so high-frequency tones are caught at their true period
        # instead of aliasing onto a subharmonic inside [min_pitch_hz, max_pitch_hz].
        search_min_lag = max(2, int(sample_rate / 1200.0))
        max_lag = min(frames.shape[1] // 2, int(sample_rate / self._cfg.min_pitch_hz))
        if max_lag <= search_min_lag:
            return []

        n = frames.shape[1]
        window = np.hanning(n).astype(np.float32)
        n_fft = 1 << (2 * n - 1).bit_length()
        pitches: list[float] = []

        for idx in np.flatnonzero(active_mask):
            frame = (frames[idx] - np.mean(frames[idx])) * window
            energy = float(np.dot(frame, frame))
            if energy <= 1e-8:
                continue

            # Fast normalized autocorrelation via FFT
            spec = np.fft.rfft(frame, n=n_fft)
            acf = np.fft.irfft(spec * np.conj(spec), n=n_fft)[: max_lag + 1]
            # Prefix/suffix cumulative energy for exact lag normalization
            sq = frame * frame
            cum = np.concatenate(([0.0], np.cumsum(sq, dtype=np.float64)))
            lags = np.arange(search_min_lag, max_lag + 1)
            e_a = cum[n - lags]
            e_b = cum[n] - cum[lags]
            denom = np.sqrt(np.maximum(e_a * e_b, 1e-12))
            corrs = (acf[search_min_lag : max_lag + 1] / denom).astype(np.float32)

            max_corr = float(np.max(corrs))
            if max_corr < self._cfg.pitch_voicing_threshold:
                continue

            # Pick the first local peak >= 90% of max_corr to avoid octave-halving.
            threshold = max(self._cfg.pitch_voicing_threshold, 0.9 * max_corr)
            best_idx = int(np.argmax(corrs))
            for k in range(1, corrs.size - 1):
                if corrs[k] >= threshold and corrs[k] >= corrs[k - 1] and corrs[k] >= corrs[k + 1]:
                    best_idx = k
                    break

            refined_lag = float(search_min_lag + best_idx)
            if 0 < best_idx < corrs.size - 1:
                y0, y1, y2 = corrs[best_idx - 1], corrs[best_idx], corrs[best_idx + 1]
                d = 2.0 * (y0 - 2.0 * y1 + y2)
                if abs(d) > 1e-6:
                    refined_lag += float(y0 - y2) / d

            f0 = sample_rate / refined_lag
            if self._cfg.min_pitch_hz <= f0 <= self._cfg.max_pitch_hz:
                pitches.append(float(f0))

        return pitches


class AsyncAcousticProcessor:
    """Bounded background worker for non-blocking acoustic analysis per voice session."""

    def __init__(
        self,
        analyzer: AcousticAnalyzer | None = None,
        on_observation: Callable[[str, AcousticObservation], Any] | None = None,
        ser_provider: SpeechEmotionProvider | None = None,
        on_ser_prediction: Callable[[str, SERPrediction], Any] | None = None,
    ) -> None:
        self._analyzer = analyzer or AcousticAnalyzer()
        self._cfg = self._analyzer.config
        self._on_observation = on_observation
        self._ser_provider = ser_provider
        self._on_ser_prediction = on_ser_prediction
        self._queue: asyncio.Queue[tuple[str, bytes, int, int, int | None, str]] = (
            asyncio.Queue(maxsize=self._cfg.max_queue_size)
        )
        self._seen_ids: deque[str] = deque(maxlen=128)
        self._worker: asyncio.Task[None] | None = None
        self._ser_warmup_task: asyncio.Task[None] | None = None
        self.latest_observation: AcousticObservation | None = None

        # Operational metrics (non-sensitive)
        self.processed_count = 0
        self.dropped_count = 0
        self.timeout_count = 0
        self.error_count = 0
        self.last_processing_ms: float | None = None
        self.max_processing_ms: float = 0.0

    @property
    def ser_enabled(self) -> bool:
        return self._ser_provider is not None

    def start(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())
        if self._ser_provider is not None and (
            self._ser_warmup_task is None or self._ser_warmup_task.done()
        ):
            self._ser_warmup_task = asyncio.create_task(self._ser_provider.warm_up())

    def submit(
        self,
        turn_id: str,
        pcm_bytes: bytes,
        sample_rate: int,
        num_channels: int = 1,
        word_count: int | None = None,
        language: str = "en",
    ) -> bool:
        """Enqueue a finalized turn buffer without blocking. Returns False if dropped/duplicate."""
        if not turn_id or not pcm_bytes:
            return False
        if turn_id in self._seen_ids:
            return False
        self._seen_ids.append(turn_id)

        if self._queue.full():
            try:
                self._queue.get_nowait()
                self._queue.task_done()
                self.dropped_count += 1
            except asyncio.QueueEmpty:
                pass
        try:
            self._queue.put_nowait(
                (turn_id, pcm_bytes, sample_rate, num_channels, word_count, language)
            )
            return True
        except asyncio.QueueFull:
            self.dropped_count += 1
            return False

    async def close(self, timeout: float = 1.0) -> None:
        if self._worker is None:
            return
        try:
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
        except (asyncio.TimeoutError, Exception):
            pass
        self._worker.cancel()
        try:
            await self._worker
        except asyncio.CancelledError:
            pass
        self._worker = None

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            (
                turn_id,
                pcm_bytes,
                sample_rate,
                num_channels,
                word_count,
                language,
            ) = await self._queue.get()
            started = time.perf_counter()
            try:
                obs = await asyncio.wait_for(
                    loop.run_in_executor(
                        None,
                        lambda: self._analyzer.analyze(
                            pcm_bytes,
                            sample_rate,
                            num_channels=num_channels,
                            word_count=word_count,
                        ),
                    ),
                    timeout=self._cfg.analysis_timeout_s,
                )
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                self.last_processing_ms = round(elapsed_ms, 2)
                self.max_processing_ms = max(self.max_processing_ms, self.last_processing_ms)
                self.processed_count += 1
                self.latest_observation = obs
                logger.info(
                    "acoustic_analysis turn=%s quality=%s duration_ms=%.1f proc_ms=%.2f",
                    turn_id,
                    obs.analysis_quality,
                    obs.duration_ms,
                    elapsed_ms,
                )
                if self._on_observation is not None:
                    res = self._on_observation(turn_id, obs)
                    if isawaitable(res):
                        await res
                if self._ser_provider is not None:
                    if obs.analysis_quality == "good":
                        try:
                            prediction = await self._ser_provider.predict(
                                pcm_bytes,
                                sample_rate,
                                num_channels=num_channels,
                                language=language,
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception as error:
                            logger.exception(
                                "SER prediction failed safely turn=%s err=%s",
                                turn_id,
                                type(error).__name__,
                            )
                            prediction = self._unavailable_ser("inference_failed")
                    else:
                        quality: SERQuality = (
                            "partial"
                            if obs.analysis_quality == "partial"
                            else "insufficient"
                        )
                        prediction = self._unavailable_ser("audio_quality", quality)

                    if self._on_ser_prediction is not None:
                        result = self._on_ser_prediction(turn_id, prediction)
                        if isawaitable(result):
                            await result
            except asyncio.TimeoutError:
                self.timeout_count += 1
                logger.warning("acoustic_analysis timeout turn=%s", turn_id)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.error_count += 1
                logger.warning(
                    "acoustic_analysis error turn=%s err=%s", turn_id, type(error).__name__
                )
            finally:
                self._queue.task_done()

    def _unavailable_ser(
        self,
        reason: SERUnavailableReason,
        quality: SERQuality = "insufficient",
    ) -> SERPrediction:
        config = self._ser_provider.config if self._ser_provider is not None else SERConfig()
        return SERPrediction.unavailable(
            reason,
            quality=quality,
            model_id=config.model_id,
            model_revision=config.revision,
        )
