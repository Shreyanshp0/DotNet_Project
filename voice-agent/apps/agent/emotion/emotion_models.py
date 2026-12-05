"""Structured, validated input/output models for V3.2 Emotion Intelligence Engine."""

import time
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.ser_models import SERPrediction

PossibleState = Literal[
    "sadness",
    "happiness",
    "anger",
    "excitement",
    "frustration",
    "nervousness",
    "neutral",
    "uncertain",
]
EvidenceStrength = Literal["none", "weak", "moderate", "strong"]
UncertaintyLevel = Literal["low", "moderate", "high"]
EmotionAnalysisQuality = Literal["usable", "limited", "insufficient"]


def _clamp_finite(value: float, low: float = 0.0, high: float = 1.0) -> float:
    if value != value or value in (float("inf"), float("-inf")):
        return 0.0
    return max(low, min(high, float(value)))


class TranscriptInput(BaseModel):
    text: str = ""
    language: str = "en"
    is_final: bool = True


class ConversationTurnContext(BaseModel):
    speaker: Literal["child", "assistant"] = "child"
    text: str = ""
    session_id: str | None = None


class EmotionAnalysisInput(BaseModel):
    schema_version: str = "1.0"
    session_id: str
    user_id: str | None = Field(default=None, max_length=120)
    child_profile_id: int | None = Field(default=None, gt=0)
    source_turn_id: str | None = None
    transcript: TranscriptInput = Field(default_factory=TranscriptInput)
    acoustic_observations: AcousticObservation | None = None
    ser_prediction: SERPrediction | None = None
    recent_turns: list[ConversationTurnContext] = Field(default_factory=list)


class EvidenceBundle(BaseModel):
    verbal: list[str] = Field(default_factory=list, max_length=4)
    acoustic: list[str] = Field(default_factory=list, max_length=4)
    ser: list[str] = Field(default_factory=list, max_length=4)
    contextual: list[str] = Field(default_factory=list, max_length=4)


class EmotionCueObservation(BaseModel):
    """Tentative conversational cue observation (non-clinical, non-diagnostic)."""

    schema_version: str = "1.0"
    analysis_type: Literal["emotion_cue_observation"] = "emotion_cue_observation"

    possible_state: PossibleState = "uncertain"
    possible_sarcasm: bool = False
    confidence: float = 0.0
    evidence_strength: EvidenceStrength = "none"
    evidence: EvidenceBundle = Field(default_factory=EvidenceBundle)
    conflicting_evidence: list[str] = Field(default_factory=list, max_length=4)
    uncertainty: UncertaintyLevel = "high"
    requires_clarification: bool = True
    analysis_quality: EmotionAnalysisQuality = "insufficient"
    language: str = "en"
    session_id: str = ""
    source_turn_id: str | None = None
    ttl_seconds: float = 120.0
    created_at_monotonic: float = Field(default_factory=time.monotonic)
    analysis_timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def is_expired(self, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        return (current - self.created_at_monotonic) > self.ttl_seconds

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_confidence(cls, v: float) -> float:
        return round(_clamp_finite(v, 0.0, 1.0), 3)


class GeminiEmotionInterpretation(BaseModel):
    """Strict structured-output schema for optional Gemini conversational interpretation."""

    model_config = ConfigDict(extra="forbid")

    possible_state: PossibleState = "uncertain"
    possible_sarcasm: bool = False
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    verbal_evidence: list[str] = Field(default_factory=list, max_length=3)
    contextual_evidence: list[str] = Field(default_factory=list, max_length=3)
    is_negated_or_past: bool = False
    child_corrected_earlier_cue: bool = False
    requires_clarification: bool = True

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_gemini_confidence(cls, v: float) -> float:
        return round(_clamp_finite(v, 0.0, 1.0), 3)
