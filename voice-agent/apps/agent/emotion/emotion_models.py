"""Structured, validated input/output models for V3.2 Emotion Intelligence Engine."""

import math
import time
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.ser_models import SERPrediction
from apps.agent.emotion.valence_arousal import ValenceArousalObservation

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
EmotionEvidenceSource = Literal["acoustic", "ser", "verbal", "gemini", "self_report", "context"]
EmotionEvidenceStatus = Literal["available", "unavailable", "rejected"]
EmotionEvidenceQuality = Literal["good", "partial", "insufficient", "not_applicable"]
EmotionConfidenceKind = Literal["heuristic", "model_score"]
InterpretationStatus = Literal["supported", "tentative", "conflicting", "insufficient", "uncertain"]
ShortEvidence = Annotated[str, Field(max_length=240)]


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


class PriorEmotionCue(BaseModel):
    possible_state: PossibleState
    interpretation_status: InterpretationStatus
    source_turn_id: str | None = None
    age_seconds: float = Field(ge=0.0, le=120.0, allow_inf_nan=False)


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
    prior_emotion_cue: PriorEmotionCue | None = None


class EvidenceBundle(BaseModel):
    verbal: list[str] = Field(default_factory=list, max_length=4)
    acoustic: list[str] = Field(default_factory=list, max_length=4)
    ser: list[str] = Field(default_factory=list, max_length=4)
    contextual: list[str] = Field(default_factory=list, max_length=4)


class EmotionEvidence(BaseModel):
    """Source-specific evidence metadata; confidence is optional and not cross-calibrated."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    source: EmotionEvidenceSource
    status: EmotionEvidenceStatus
    quality: EmotionEvidenceQuality
    state: PossibleState | None = None
    summary: str | None = Field(default=None, max_length=240)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    confidence_kind: EmotionConfidenceKind | None = None
    source_id: str | None = Field(default=None, max_length=120)
    source_turn_id: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def validate_confidence_kind(self) -> "EmotionEvidence":
        if (self.confidence is None) != (self.confidence_kind is None):
            raise ValueError("Confidence and its source-specific kind must be provided together.")
        expected_kind = {
            "verbal": "heuristic",
            "ser": "model_score",
            "gemini": "model_score",
        }.get(self.source)
        if self.confidence_kind is not None and self.confidence_kind != expected_kind:
            raise ValueError("Confidence kind does not match the evidence source.")
        return self


class EmotionConflict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[EmotionEvidenceSource] = Field(min_length=2, max_length=3)
    summary: str = Field(max_length=240)
    resolution: Literal[
        "self_report_precedence", "reduced_certainty", "abstained"
    ]

    @field_validator("sources")
    @classmethod
    def sources_are_distinct(
        cls, values: list[EmotionEvidenceSource]
    ) -> list[EmotionEvidenceSource]:
        if len(set(values)) != len(values):
            raise ValueError("Conflict sources must be distinct.")
        return values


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
    interpretation_status: InterpretationStatus = "insufficient"
    evidence_sources: list[EmotionEvidence] = Field(default_factory=list, max_length=6)
    source_conflicts: list[EmotionConflict] = Field(default_factory=list, max_length=4)
    uncertainty_reasons: list[str] = Field(default_factory=list, max_length=4)
    self_report_present: bool = False
    child_correction: bool = False
    valence_arousal: ValenceArousalObservation = Field(
        default_factory=ValenceArousalObservation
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

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    possible_state: PossibleState = "uncertain"
    possible_sarcasm: bool = False
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    verbal_evidence: list[ShortEvidence] = Field(default_factory=list, max_length=3)
    contextual_evidence: list[ShortEvidence] = Field(default_factory=list, max_length=3)
    is_negated_or_past: bool = False
    child_corrected_earlier_cue: bool = False
    requires_clarification: bool = True
    valence: float | None = Field(default=None, ge=-1.0, le=1.0)
    arousal: float | None = Field(default=None, ge=0.0, le=1.0)
    valence_basis: Literal["verbal", "context"] | None = None
    arousal_basis: Literal["verbal", "context"] | None = None

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_gemini_confidence(cls, v: float) -> float:
        value = float(v)
        if not math.isfinite(value):
            raise ValueError("Gemini confidence must be finite.")
        return round(value, 3)

    @model_validator(mode="after")
    def validate_dimension_basis(self) -> "GeminiEmotionInterpretation":
        if (self.valence is None) != (self.valence_basis is None):
            raise ValueError("Valence and its evidence basis must be provided together.")
        if (self.arousal is None) != (self.arousal_basis is None):
            raise ValueError("Arousal and its evidence basis must be provided together.")
        return self
