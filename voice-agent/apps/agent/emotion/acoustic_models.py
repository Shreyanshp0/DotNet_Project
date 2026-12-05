"""Structured, versioned output models for V3.1 acoustic observations."""

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def _sanitize_finite(value: float | None) -> float | None:
    if value is None:
        return None
    # Reject NaN and +/-Infinity
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return float(value)


class AcousticObservation(BaseModel):
    """Objective acoustic measurements for a single speech segment.

    Contains no transcript, personal identity, or emotion classification.
    """

    schema_version: str = "1.0"
    feature_version: str = "1.0"
    analysis_type: Literal["acoustic_observation"] = "acoustic_observation"

    duration_ms: float = Field(default=0.0, ge=0.0)
    speech_duration_ms: float = Field(default=0.0, ge=0.0)
    silence_duration_ms: float = Field(default=0.0, ge=0.0)
    speaking_rate_wpm: float | None = Field(default=None, ge=0.0)

    rms_energy_mean: float | None = Field(default=None, ge=0.0, le=1.0)
    rms_energy_variance: float | None = Field(default=None, ge=0.0, le=1.0)

    pitch_mean_hz: float | None = Field(default=None, ge=0.0)
    pitch_median_hz: float | None = Field(default=None, ge=0.0)
    pitch_std_hz: float | None = Field(default=None, ge=0.0)
    pitch_range_hz: float | None = Field(default=None, ge=0.0)
    voiced_frame_ratio: float | None = None
    speech_rms_energy_median: float | None = None
    speech_rms_energy_mad: float | None = None
    speech_rms_energy_p90: float | None = None
    spectral_centroid_hz: float | None = None
    spectral_bandwidth_hz: float | None = None
    spectral_rolloff_hz: float | None = None
    spectral_flux: float | None = None
    zero_crossing_rate: float | None = None
    mfcc_mean: list[float] | None = Field(default=None, max_length=13)
    mfcc_std: list[float] | None = Field(default=None, max_length=13)
    clipped_sample_ratio: float | None = None

    pause_count: int = Field(default=0, ge=0)
    average_pause_duration_ms: float | None = Field(default=None, ge=0.0)
    longest_pause_duration_ms: float | None = Field(default=None, ge=0.0)
    pause_duration_p50_ms: float | None = None
    pause_duration_p90_ms: float | None = None
    quality_reasons: list[str] = Field(default_factory=list, max_length=8)

    analysis_quality: Literal["good", "partial", "insufficient"] = "insufficient"
    sample_rate: int = Field(default=16000, gt=0)
    analysis_timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @field_validator(
        "duration_ms",
        "speech_duration_ms",
        "silence_duration_ms",
        mode="before",
    )
    @classmethod
    def _ensure_non_negative_duration(cls, v: float) -> float:
        clean = _sanitize_finite(v)
        return max(0.0, clean) if clean is not None else 0.0

    @field_validator(
        "speaking_rate_wpm",
        "rms_energy_mean",
        "rms_energy_variance",
        "pitch_mean_hz",
        "pitch_median_hz",
        "pitch_std_hz",
        "pitch_range_hz",
        "voiced_frame_ratio",
        "speech_rms_energy_median",
        "speech_rms_energy_mad",
        "speech_rms_energy_p90",
        "spectral_centroid_hz",
        "spectral_bandwidth_hz",
        "spectral_rolloff_hz",
        "spectral_flux",
        "zero_crossing_rate",
        "clipped_sample_ratio",
        "average_pause_duration_ms",
        "longest_pause_duration_ms",
        "pause_duration_p50_ms",
        "pause_duration_p90_ms",
        mode="before",
    )
    @classmethod
    def _ensure_finite_optional(cls, v: float | None) -> float | None:
        return _sanitize_finite(v)

    @field_validator("voiced_frame_ratio", "zero_crossing_rate", "clipped_sample_ratio")
    @classmethod
    def _ensure_ratio_bounds(cls, value: float | None) -> float | None:
        if value is not None and not 0.0 <= value <= 1.0:
            raise ValueError("ratio must be between 0 and 1")
        return value

    @field_validator("mfcc_mean", "mfcc_std", mode="before")
    @classmethod
    def _ensure_finite_mfcc(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        cleaned = [_sanitize_finite(item) for item in value]
        if any(item is None for item in cleaned):
            return None
        return [float(item) for item in cleaned]

    @model_validator(mode="after")
    def _validate_mfcc_dimensions(self) -> "AcousticObservation":
        if (
            self.mfcc_mean is not None
            and self.mfcc_std is not None
            and len(self.mfcc_mean) != len(self.mfcc_std)
        ):
            raise ValueError("MFCC mean and standard deviation dimensions must match")
        return self
