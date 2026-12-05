"""Optional, non-clinical valence/arousal coordinates and descriptive vocal activity."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

VocalActivation = Literal[
    "lower_than_baseline",
    "typical",
    "higher_than_baseline",
    "mixed",
    "unavailable",
]
DimensionBasis = Literal["explicit_self_report", "gemini_context"]
DimensionUncertainty = Literal["low", "moderate", "high"]


class ValenceArousalObservation(BaseModel):
    """Illustrative dimensions, not calibrated or clinically validated measurements."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    valence: float | None = Field(default=None, ge=-1.0, le=1.0)
    arousal: float | None = Field(default=None, ge=0.0, le=1.0)
    valence_basis: DimensionBasis | None = None
    arousal_basis: DimensionBasis | None = None
    vocal_activation: VocalActivation = "unavailable"
    uncertainty: DimensionUncertainty = "high"

    @model_validator(mode="after")
    def validate_dimension_basis(self) -> "ValenceArousalObservation":
        if (self.valence is None) != (self.valence_basis is None):
            raise ValueError("Valence and its evidence basis must be provided together.")
        if (self.arousal is None) != (self.arousal_basis is None):
            raise ValueError("Arousal and its evidence basis must be provided together.")
        return self
