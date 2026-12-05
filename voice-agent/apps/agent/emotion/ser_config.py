"""Configuration for the optional local speech-emotion model."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SERConfig:
    model_id: str = "superb/wav2vec2-base-superb-er"
    revision: str = "441a7599c3b22107314dcbd9166621c5c83f2cc5"
    device: Literal["auto", "cpu", "cuda"] = "cpu"
    timeout_seconds: float = 2.0
    min_audio_duration_ms: int = 1200
    max_audio_duration_ms: int = 8000
    min_confidence: float = 0.55
