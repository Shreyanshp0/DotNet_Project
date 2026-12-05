"""Validated outputs from optional speech-emotion recognition."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SEREmotion = Literal["neutral", "happiness", "anger", "sadness"]
SERQuality = Literal["good", "partial", "insufficient"]
SERUnavailableReason = Literal[
    "audio_quality",
    "busy",
    "dependency_missing",
    "inference_failed",
    "invalid_audio",
    "model_load_failed",
    "short_audio",
    "timeout",
    "too_long",
    "unsupported_language",
    "unsupported_model",
]


class SERPrediction(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    emotion: SEREmotion | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    probabilities: dict[SEREmotion, float] = Field(default_factory=dict)
    quality: SERQuality = "insufficient"
    model_id: str = "superb/wav2vec2-base-superb-er"
    model_revision: str = "441a7599c3b22107314dcbd9166621c5c83f2cc5"
    inference_time_ms: float | None = Field(default=None, ge=0.0)
    uncertain: bool = True
    unavailable_reason: SERUnavailableReason | None = None

    @field_validator("probabilities")
    @classmethod
    def validate_probability_values(
        cls, values: dict[SEREmotion, float]
    ) -> dict[SEREmotion, float]:
        if any(not 0.0 <= value <= 1.0 for value in values.values()):
            raise ValueError("SER probabilities must be between zero and one.")
        return values

    @model_validator(mode="after")
    def validate_probabilities(self) -> "SERPrediction":
        if self.quality == "good":
            if self.emotion is None or self.emotion not in self.probabilities:
                raise ValueError("A good SER result must contain its predicted emotion.")
            if abs(sum(self.probabilities.values()) - 1.0) > 0.02:
                raise ValueError("SER probabilities must sum to approximately one.")
            if abs(self.confidence - self.probabilities[self.emotion]) > 0.001:
                raise ValueError("SER confidence must match its predicted emotion.")
        elif self.emotion is not None or self.probabilities:
            raise ValueError("Unavailable SER results cannot contain an emotion prediction.")
        return self

    @classmethod
    def unavailable(
        cls,
        reason: SERUnavailableReason,
        *,
        quality: SERQuality = "insufficient",
        model_id: str = "superb/wav2vec2-base-superb-er",
        model_revision: str = "441a7599c3b22107314dcbd9166621c5c83f2cc5",
        inference_time_ms: float | None = None,
    ) -> "SERPrediction":
        return cls(
            quality=quality,
            model_id=model_id,
            model_revision=model_revision,
            inference_time_ms=inference_time_ms,
            unavailable_reason=reason,
        )
