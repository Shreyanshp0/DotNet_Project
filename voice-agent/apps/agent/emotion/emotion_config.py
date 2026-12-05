"""Configuration and conservative confidence policies for V3.2 Emotion Intelligence Engine."""

from dataclasses import dataclass


@dataclass(frozen=True)
class EmotionConfig:
    """Centralized thresholds, limits, and confidence bounds."""

    max_recent_turns: int = 4
    max_evidence_items: int = 4
    provider_timeout_s: float = 2.5

    # Conservative confidence bounds (heuristic only, never calibrated probabilities)
    max_confidence: float = 0.85
    uncertain_threshold: float = 0.40
    moderate_strength_threshold: float = 0.55
    strong_strength_threshold: float = 0.72

    # Acoustic baseline comparison tolerances (relative to session's own baseline)
    speech_rate_delta_ratio: float = 0.25
    energy_delta_ratio: float = 0.40
    long_pause_ms: float = 600.0

    # SER is weak supporting evidence and cannot independently create high confidence.
    ser_min_confidence: float = 0.55
    ser_conflict_penalty: float = 0.08
    ser_state_confidence_cap: float = 0.45
    ser_reliability_weight: float = 0.45
    gemini_min_confidence: float = 0.45
    gemini_state_confidence_cap: float = 0.65
    interpretation_conflict_penalty: float = 0.10
