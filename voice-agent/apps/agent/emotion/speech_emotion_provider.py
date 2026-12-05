"""Lazy, local Transformers provider for the optional English SER model."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Mapping
from functools import lru_cache
from typing import Any, Protocol

import numpy as np

from apps.agent.emotion.acoustic_analyzer import AcousticAnalyzer
from apps.agent.emotion.acoustic_config import AcousticConfig
from apps.agent.emotion.ser_config import SERConfig
from apps.agent.emotion.ser_models import (
    SEREmotion,
    SERPrediction,
    SERQuality,
    SERUnavailableReason,
)

logger = logging.getLogger("mindcare-ser")

_LABEL_MAP: dict[str, SEREmotion] = {
    "neu": "neutral",
    "neutral": "neutral",
    "hap": "happiness",
    "happy": "happiness",
    "happiness": "happiness",
    "ang": "anger",
    "angry": "anger",
    "anger": "anger",
    "sad": "sadness",
    "sadness": "sadness",
}


class SpeechEmotionProvider(Protocol):
    config: SERConfig

    async def warm_up(self) -> None: ...

    async def predict(
        self, audio: bytes, sample_rate: int, num_channels: int = 1, language: str = "en"
    ) -> SERPrediction: ...


class TransformersSpeechEmotionProvider:
    def __init__(self, config: SERConfig | None = None) -> None:
        self.config = config or SERConfig()
        self._lock = threading.Lock()
        self._torch: Any = None
        self._processor: Any = None
        self._model: Any = None
        self._device: str | None = None
        self._labels: list[SEREmotion] = []

    async def warm_up(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, self._warm_up_sync)
        except Exception as error:
            logger.exception("SER model warm-up failed: %s", type(error).__name__)

    def _warm_up_sync(self) -> None:
        with self._lock:
            self._ensure_loaded()

    async def predict(
        self, audio: bytes, sample_rate: int, num_channels: int = 1, language: str = "en"
    ) -> SERPrediction:
        started = time.perf_counter()
        loop = asyncio.get_running_loop()
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    self._predict_sync,
                    audio,
                    sample_rate,
                    num_channels,
                    language,
                ),
                timeout=self.config.timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning("SER prediction timed out after %.2fs", self.config.timeout_seconds)
            return self._unavailable("timeout", started)

    def _predict_sync(
        self, audio: bytes, sample_rate: int, num_channels: int, language: str
    ) -> SERPrediction:
        started = time.perf_counter()
        language_key = (language or "").strip().lower()
        if language_key not in ("en", "english"):
            return self._unavailable("unsupported_language", started)

        supported_rates = AcousticConfig().supported_sample_rates
        if (
            sample_rate not in supported_rates
            or num_channels not in (1, 2)
            or not audio
            or len(audio) % (2 * num_channels)
        ):
            return self._unavailable("invalid_audio", started)

        frame_count = len(audio) // (2 * num_channels)
        duration_ms = frame_count * 1000 / sample_rate
        if duration_ms < self.config.min_audio_duration_ms:
            return self._unavailable("short_audio", started)
        if duration_ms > self.config.max_audio_duration_ms:
            return self._unavailable("too_long", started)

        waveform = AcousticAnalyzer._to_mono_float32(audio, num_channels)
        if waveform is None or waveform.size == 0:
            return self._unavailable("invalid_audio", started)
        if sample_rate != 16000:
            waveform = AcousticAnalyzer._resample(waveform, sample_rate, 16000)
        rms = float(np.sqrt(np.mean(waveform * waveform)))
        clipped_ratio = float(np.mean(np.abs(waveform) >= 0.999))
        if rms < 0.003 or clipped_ratio > 0.05:
            return self._unavailable("audio_quality", started, quality="partial")

        if not self._lock.acquire(blocking=False):
            return self._unavailable("busy", started, quality="partial")
        try:
            self._ensure_loaded()
            inputs = self._processor(
                waveform,
                sampling_rate=16000,
                return_tensors="pt",
            )
            inputs = {key: value.to(self._device) for key, value in inputs.items()}
            with self._torch.inference_mode():
                logits = self._model(**inputs).logits[0]
                scores = self._torch.softmax(logits, dim=-1).cpu().tolist()

            if len(scores) != len(self._labels):
                return self._unavailable("unsupported_model", started)
            probabilities = {
                label: float(score) for label, score in zip(self._labels, scores, strict=True)
            }
            emotion = max(probabilities, key=probabilities.__getitem__)
            confidence = probabilities[emotion]
            return SERPrediction(
                emotion=emotion,
                confidence=confidence,
                probabilities=probabilities,
                quality="good",
                model_id=self.config.model_id,
                model_revision=self.config.revision,
                inference_time_ms=(time.perf_counter() - started) * 1000.0,
                uncertain=confidence < self.config.min_confidence,
            )
        except ImportError as error:
            logger.warning("SER dependencies unavailable: %s", type(error).__name__)
            return self._unavailable("dependency_missing", started)
        except Exception as error:
            logger.exception("SER model inference failed: %s", type(error).__name__)
            reason = "model_load_failed" if self._model is None else "inference_failed"
            return self._unavailable(reason, started)
        finally:
            self._lock.release()

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        import torch
        from transformers import AutoFeatureExtractor, AutoModelForAudioClassification

        device = self.config.device
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA was requested but is unavailable.")

        processor = AutoFeatureExtractor.from_pretrained(
            self.config.model_id,
            revision=self.config.revision,
            trust_remote_code=False,
        )
        model = AutoModelForAudioClassification.from_pretrained(
            self.config.model_id,
            revision=self.config.revision,
            trust_remote_code=False,
            use_safetensors=False,
        )
        labels = self._map_labels(model.config.id2label)
        model.to(device)
        model.eval()
        self._torch = torch
        self._processor = processor
        self._model = model
        self._device = device
        self._labels = labels

    @staticmethod
    def _map_labels(id2label: Mapping[int | str, str]) -> list[SEREmotion]:
        labels: list[SEREmotion] = []
        for _, value in sorted(id2label.items(), key=lambda item: int(item[0])):
            label = _LABEL_MAP.get(str(value).strip().lower())
            if label is None:
                raise ValueError("The configured model has unsupported emotion labels.")
            labels.append(label)
        if not labels or len(set(labels)) != len(labels):
            raise ValueError("The configured model has an unsupported label mapping.")
        return labels

    def _unavailable(
        self,
        reason: SERUnavailableReason,
        started: float,
        *,
        quality: SERQuality = "insufficient",
    ) -> SERPrediction:
        return SERPrediction.unavailable(
            reason,
            quality=quality,
            model_id=self.config.model_id,
            model_revision=self.config.revision,
            inference_time_ms=(time.perf_counter() - started) * 1000.0,
        )


@lru_cache(maxsize=4)
def get_ser_provider(config: SERConfig) -> TransformersSpeechEmotionProvider:
    """Reuse the lazily loaded model across child sessions in this worker process."""
    return TransformersSpeechEmotionProvider(config)
