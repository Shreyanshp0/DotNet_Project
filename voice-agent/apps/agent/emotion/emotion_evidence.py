"""Verbal, acoustic, and contextual evidence evaluation and conservative fusion."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.emotion_config import EmotionConfig
from apps.agent.emotion.emotion_models import (
    ConversationTurnContext,
    EmotionCueObservation,
    GeminiEmotionInterpretation,
    PossibleState,
)
from apps.agent.emotion.ser_models import SERPrediction
from apps.agent.emotion.valence_arousal import VocalActivation

_NEGATION_PREFIX = r"(?:not|never|don't|do not|didn't|am not|i'm not|isn't|nahi|nahin|नहीं|मत)"

_CORRECTION_PATTERNS = (
    re.compile(r"\b(?:no,?\s*)?(?:i(?:'m| am)\s+not|i\s+don'?t\s+feel)\s+(?:sad|happy|upset|angry|frustrated|worried|nervous|scared|anxious)\b", re.I),
    re.compile(r"\b(?:actually|really),?\s*i(?:'m| am)\s+(?:fine|okay|ok|good)\b", re.I),
    re.compile(r"(?:नहीं\s*,?\s*मैं\s*(?:ठीक|उदास नहीं|परेशान नहीं)\s*हूँ|nahi\s+main\s+theek\s+hoon)", re.I),
)

_REFUSAL_PATTERNS = (
    re.compile(r"\b(?:i\s+don'?t\s+want\s+to\s+talk|leave\s+me\s+alone|don'?t\s+ask\s+me)\b", re.I),
    re.compile(r"(?:बात\s+नहीं\s+करनी|मुझे\s+बात\s+नहीं\s+करनी)", re.I),
)

_QUESTION_ABOUT_EMOTION = re.compile(
    r"\b(?:what\s+(?:does|is)\s+(?:sadness|anger|frustration|anxiety|excitement)|why\s+do\s+people\s+feel)\b",
    re.I,
)
_SELF_REPORT_NEUTRAL = re.compile(
    r"\b(?:i(?:'m| am)\s+(?:fine|okay|ok|good)|i\s+feel\s+(?:fine|okay|ok|good))\b|"
    r"(?:main\s+theek\s+hoon|मैं\s+ठीक\s+हूँ)",
    re.I,
)
_LOW_AROUSAL_SELF_REPORT = re.compile(
    r"\b(?:i(?:'m| am)\s+|i\s+feel\s+)(?:very\s+)?(?:calm|relaxed|peaceful)\b",
    re.I,
)
_HIGH_AROUSAL_SELF_REPORT = re.compile(
    r"\b(?:i(?:'m| am)\s+|i\s+feel\s+)(?:very\s+)?(?:energetic|energized|full\s+of\s+energy)\b",
    re.I,
)

_PAST_MARKERS = re.compile(r"\b(?:yesterday|last\s+week|last\s+month|earlier|used\s+to|was\s+scary|was\s+sad)\b|कल\s+.*था", re.I)
_PRESENT_ANCHORS = re.compile(r"\b(?:still|now|right\s+now|today)\b|अभी|आज", re.I)

_SARCASTIC_POSITIVE_PATTERNS = (
    re.compile(r"\b(?:oh,?\s*(?:yeah|sure|great|wonderful|excellent|fantastic|perfect))\b", re.I),
    re.compile(r"\b(?:just|totally|super|really)\s+(?:great|excellent|wonderful|amazing|fantastic|perfect|awesome|fine)\b", re.I),
    re.compile(r"\b(?:it\s+was|day\s+was|everything\s+is)\s+(?:just\s+)?(?:excellent|wonderful|fantastic|amazing|great|perfect)\b", re.I),
    re.compile(r"\bbest\s+day\s+ever\b", re.I),
    re.compile(r"(?:बहुत\s+बढ़िया|एकदम\s+मस्त|क्या\s+बात\s+है)", re.I),
    re.compile(r"\b(?:haan\s+haan\s+sab\s+(?:badhiya|theek)|sab\s+theek\s+hi\s+hai|ekdum\s+mast|bahut\s+maze\s+aa\s+rahe)\b", re.I),
)

_CUE_PATTERNS: dict[PossibleState, tuple[re.Pattern[str], ...]] = {
    "sadness": (
        re.compile(r"\b(?:(?:i(?:'m| am)\s+(?:sad|upset|lonely))|(?:feel(?:ing)?\s+(?:really\s+)?(?:low|sad|down|lonely))|want\s+to\s+cry|miss\s+my)\b", re.I),
        re.compile(r"(?:उदास|दुखी|रोने\s+का\s+मन|अकेला\s+लग|मन\s+नहीं\s+लग|दिल\s+भारी)", re.I),
        re.compile(r"\b(?:udaas|dukhi|rona\s+aa\s+raha|akela\s+lag|mann?\s+nahi\s+lag|kuch\s+acha\s+nahi\s+lag|mood\s+kharab)\b", re.I),
    ),
    "frustration": (
        re.compile(r"\b(?:can'?t\s+do\s+this|cannot\s+do\s+it|tried\s+so\s+many\s+times|so\s+annoying|giving\s+up|frustrated)\b", re.I),
        re.compile(r"(?:परेशान|हो\s+नहीं\s+रहा|थक\s+गया|थक\s+गई|दिमाग\s+खराब|तंग\s+आ\s+गया)", re.I),
        re.compile(r"\b(?:pareshan|nahi\s+ho\s+raha|thak\s+gaya|dimag\s+kharab|tang\s+aa\s+gaya|pak\s+gaya)\b", re.I),
    ),
    "nervousness": (
        re.compile(r"\b(?:i(?:'m| am)\s+(?:scared|worried|afraid|anxious)|scared\s+about|nervous|worried\s+about|afraid\s+of|anxious\s+about)\b", re.I),
        re.compile(r"(?:डर\s+लग\s+रहा|चिंता\s+हो\s+रही|घबराहट|बेचैन)", re.I),
        re.compile(r"\b(?:darr?\s+lag\s+raha|tension\s+ho\s+rahi|ghabrahat|bechain)\b", re.I),
    ),
    "excitement": (
        re.compile(r"\b(?:i\s+won|we\s+won|i(?:'m| am)\s+excited|so\s+excited|can'?t\s+wait|best\s+day|yay)\b", re.I),
        re.compile(r"(?:बहुत\s+खुश|मज़ा\s+आ\s+गया|जीत\s+गया|जीत\s+गई)", re.I),
        re.compile(r"\b(?:bahut\s+khush|maza\s+aa\s+gaya|jeet\s+gaya)\b", re.I),
    ),
    "happiness": (
        re.compile(r"\b(?:i(?:'m| am)\s+happy|i\s+feel\s+happy)\b", re.I),
        re.compile(r"(?:मैं\s+खुश\s+हूँ|बहुत\s+खुश)", re.I),
        re.compile(r"\b(?:main\s+khush\s+hoon|bahut\s+khush)\b", re.I),
    ),
    "anger": (
        re.compile(r"\b(?:i(?:'m| am)\s+angry|i\s+feel\s+angry|i(?:'m| am)\s+mad)\b", re.I),
        re.compile(r"(?:मुझे\s+गुस्सा\s+आ\s+रहा|मैं\s+गुस्सा\s+हूँ)", re.I),
        re.compile(r"\b(?:mujhe\s+gussa\s+aa\s+raha|main\s+gussa\s+hoon)\b", re.I),
    ),
}


@dataclass
class VerbalAssessment:
    state: PossibleState = "uncertain"
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    corrected: bool = False
    negated_or_past: bool = False
    sarcastic_candidate: bool = False
    explicit_self_report: bool = False
    ser_blocked: bool = False
    denied_state: PossibleState | None = None
    valence: float | None = None
    arousal: float | None = None


@dataclass
class AcousticAssessment:
    available: bool = False
    is_silent: bool = False
    evidence: list[str] = field(default_factory=list)
    quality: str = "insufficient"
    flat_or_low_affect: bool = False
    vocal_activation: VocalActivation = "unavailable"


_EXPLICIT_SELF_REPORT = re.compile(
    r"\b(?:i(?:'m| am)\s+(?:feeling\s+)?(?:really\s+)?(?:sad|upset|lonely|happy|angry|mad|frustrated|"
    r"worried|scared|nervous|anxious|excited)|i\s+feel(?:ing)?\s+(?:really\s+)?"
    r"(?:sad|upset|lonely|happy|angry|mad|frustrated|worried|scared|nervous|anxious|"
    r"excited|low|down))\b|"
    r"(?:मैं\s+(?:बहुत\s+)?(?:उदास|दुखी|खुश|गुस्सा|परेशान)\s+हूँ|"
    r"मुझे\s+(?:डर|चिंता|घबराहट)\s+लग\s+रही)|"
    r"\b(?:main\s+(?:bahut\s+)?(?:udaas|dukhi|khush|gussa|pareshan)\s+hoon|"
    r"mujhe\s+(?:darr?|tension|ghabrahat)\s+lag)\b",
    re.I,
)
_DENIED_STATE_PATTERNS: tuple[tuple[PossibleState, re.Pattern[str]], ...] = (
    ("sadness", re.compile(r"\b(?:sad|upset|lonely|udaas|dukhi)\b|उदास|दुखी", re.I)),
    ("happiness", re.compile(r"\b(?:happy|khush)\b|खुश", re.I)),
    ("anger", re.compile(r"\b(?:angry|mad|gussa)\b|गुस्सा", re.I)),
    ("frustration", re.compile(r"\b(?:frustrated|pareshan)\b|परेशान", re.I)),
    ("nervousness", re.compile(r"\b(?:worried|nervous|scared|anxious)\b|डर|चिंता", re.I)),
    ("excitement", re.compile(r"\bexcited\b|उत्साहित", re.I)),
)


def _valence_for_state(state: PossibleState) -> float | None:
    return {
        "sadness": -0.65,
        "happiness": 0.65,
        "anger": -0.55,
        "frustration": -0.45,
        "nervousness": -0.35,
        "neutral": 0.0,
    }.get(state)


def _denied_state(text: str) -> PossibleState | None:
    return next(
        (state for state, pattern in _DENIED_STATE_PATTERNS if pattern.search(text)),
        None,
    )


def evaluate_verbal(text: str, language: str = "en") -> VerbalAssessment:
    cleaned = (text or "").strip()
    if not cleaned:
        return VerbalAssessment(state="uncertain", confidence=0.0)

    for pat in _CORRECTION_PATTERNS:
        if pat.search(cleaned):
            return VerbalAssessment(
                state="uncertain",
                confidence=0.60,
                evidence=["Child explicitly clarified or corrected an earlier interpretation."],
                corrected=True,
                explicit_self_report=True,
                ser_blocked=True,
                denied_state=_denied_state(cleaned),
            )

    for pat in _REFUSAL_PATTERNS:
        if pat.search(cleaned):
            return VerbalAssessment(
                state="uncertain",
                confidence=0.25,
                evidence=["Child indicated they do not want to talk about this right now."],
                ser_blocked=True,
            )

    if _QUESTION_ABOUT_EMOTION.search(cleaned):
        return VerbalAssessment(
            state="uncertain",
            confidence=0.55,
            evidence=["Utterance is a general question about emotions rather than a personal state."],
            negated_or_past=True,
            ser_blocked=True,
        )

    if _PAST_MARKERS.search(cleaned) and not _PRESENT_ANCHORS.search(cleaned):
        return VerbalAssessment(
            state="uncertain",
            confidence=0.30,
            evidence=["Utterance describes a past event rather than current emotional state."],
            negated_or_past=True,
            ser_blocked=True,
        )

    # Check for explicit negation of emotion words
    if re.search(rf"\b{_NEGATION_PREFIX}\s+(?:sad|happy|angry|frustrated|worried|nervous|scared|excited|udaas|pareshan)\b", cleaned, re.I):
        return VerbalAssessment(
            state="uncertain",
            confidence=0.50,
            evidence=["Emotion term appears in a negated phrase."],
            negated_or_past=True,
            explicit_self_report=True,
            ser_blocked=True,
            denied_state=_denied_state(cleaned),
        )

    if _SELF_REPORT_NEUTRAL.search(cleaned):
        arousal = 0.2 if _LOW_AROUSAL_SELF_REPORT.search(cleaned) else None
        return VerbalAssessment(
            state="neutral",
            confidence=0.58,
            evidence=["Child explicitly described their current state as okay."],
            explicit_self_report=True,
            valence=0.0,
            arousal=arousal,
        )

    if _LOW_AROUSAL_SELF_REPORT.search(cleaned) or _HIGH_AROUSAL_SELF_REPORT.search(cleaned):
        return VerbalAssessment(
            state="uncertain",
            confidence=0.58,
            evidence=["Child explicitly described their level of activation."],
            explicit_self_report=True,
            arousal=(
                0.2 if _LOW_AROUSAL_SELF_REPORT.search(cleaned) else 0.8
            ),
        )

    is_sarcastic_candidate = any(pat.search(cleaned) for pat in _SARCASTIC_POSITIVE_PATTERNS)

    for state, patterns in _CUE_PATTERNS.items():
        for pat in patterns:
            if pat.search(cleaned):
                explicit = bool(_EXPLICIT_SELF_REPORT.search(cleaned))
                return VerbalAssessment(
                    state=state,
                    confidence=0.62,
                    evidence=[f"Verbal phrasing suggests possible {state} ({language})."],
                    sarcastic_candidate=is_sarcastic_candidate,
                    explicit_self_report=explicit,
                    valence=_valence_for_state(state) if explicit else None,
                )

    return VerbalAssessment(state="uncertain", confidence=0.25, sarcastic_candidate=is_sarcastic_candidate)


def evaluate_acoustic(
    obs: AcousticObservation | None,
    baseline: AcousticObservation | None,
    cfg: EmotionConfig,
    *,
    baseline_scope: str = "session",
) -> AcousticAssessment:
    if obs is None or obs.analysis_quality == "insufficient":
        return AcousticAssessment(available=False, quality="insufficient")

    if obs.analysis_quality == "partial":
        return AcousticAssessment(
            available=False,
            quality="partial",
        )

    notes: list[str] = []
    activation_directions: list[str] = []
    activation_feature_count = 0
    is_silent = obs.speech_duration_ms <= 0.0
    if is_silent:
        notes.append("Audio segment contained no detected speech.")
        return AcousticAssessment(available=True, is_silent=True, evidence=notes, quality=obs.analysis_quality)

    if obs.longest_pause_duration_ms is not None and obs.longest_pause_duration_ms >= cfg.long_pause_ms:
        notes.append(f"Observed a {int(obs.longest_pause_duration_ms)} ms pause in speech.")

    if obs.pitch_mean_hz is None:
        notes.append("Pitch could not be reliably estimated from this audio segment.")

    flat_or_low_affect = False
    if (
        obs.analysis_quality == "good"
        and baseline is not None
        and baseline.analysis_quality == "good"
    ):
        baseline_description = (
            "the child's established baseline"
            if baseline_scope == "personalized"
            else "the session's earlier baseline"
        )
        current_energy = (
            obs.speech_rms_energy_median
            if obs.speech_rms_energy_median is not None
            else obs.rms_energy_mean
        )
        baseline_energy = (
            baseline.speech_rms_energy_median
            if baseline.speech_rms_energy_median is not None
            else baseline.rms_energy_mean
        )
        if (
            current_energy is not None
            and baseline_energy is not None
            and baseline_energy > 1e-6
        ):
            activation_feature_count += 1
            delta = (current_energy - baseline_energy) / baseline_energy
            if abs(delta) >= cfg.energy_delta_ratio:
                direction = "higher" if delta > 0 else "lower"
                activation_directions.append(direction)
                notes.append(f"Speaking energy was {direction} than {baseline_description}.")
                if delta <= -cfg.energy_delta_ratio:
                    flat_or_low_affect = True

        if (
            obs.pitch_std_hz is not None
            and baseline.pitch_std_hz is not None
            and baseline.pitch_std_hz > 1.0
        ):
            if obs.pitch_std_hz <= 0.65 * baseline.pitch_std_hz:
                flat_or_low_affect = True
                notes.append(f"Pitch variation was lower than {baseline_description}.")
            elif obs.pitch_std_hz >= 1.5 * baseline.pitch_std_hz:
                notes.append(f"Pitch variation was higher than {baseline_description}.")

        if (
            obs.speaking_rate_wpm is not None
            and baseline.speaking_rate_wpm is not None
            and baseline.speaking_rate_wpm > 0
        ):
            activation_feature_count += 1
            r_delta = (obs.speaking_rate_wpm - baseline.speaking_rate_wpm) / baseline.speaking_rate_wpm
            if abs(r_delta) >= cfg.speech_rate_delta_ratio:
                direction = "faster" if r_delta > 0 else "slower"
                activation_directions.append("higher" if r_delta > 0 else "lower")
                notes.append(f"Speaking rate was {direction} than {baseline_description}.")

        if (
            obs.average_pause_duration_ms is not None
            and baseline.average_pause_duration_ms is not None
            and obs.average_pause_duration_ms
            >= baseline.average_pause_duration_ms * 1.5 + 150.0
        ):
            notes.append(f"Average pause duration was longer than {baseline_description}.")

    if not notes:
        notes.append(f"Acoustic observation available (quality: {obs.analysis_quality}).")

    if "higher" in activation_directions and "lower" in activation_directions:
        vocal_activation: VocalActivation = "mixed"
    elif "higher" in activation_directions:
        vocal_activation = "higher_than_baseline"
    elif "lower" in activation_directions:
        vocal_activation = "lower_than_baseline"
    elif activation_feature_count:
        vocal_activation = "typical"
    else:
        vocal_activation = "unavailable"

    return AcousticAssessment(
        available=True,
        is_silent=False,
        evidence=notes[: cfg.max_evidence_items],
        quality=obs.analysis_quality,
        flat_or_low_affect=flat_or_low_affect,
        vocal_activation=vocal_activation,
    )


@dataclass
class SERAssessment:
    available: bool = False
    state: PossibleState | None = None
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)


def evaluate_ser(
    prediction: SERPrediction | None,
    cfg: EmotionConfig,
    *,
    blocked: bool = False,
) -> SERAssessment:
    if (
        prediction is None
        or blocked
        or prediction.quality != "good"
        or prediction.emotion is None
        or prediction.uncertain
        or prediction.confidence < cfg.ser_min_confidence
    ):
        return SERAssessment()

    return SERAssessment(
        available=True,
        state=prediction.emotion,
        confidence=prediction.confidence,
        evidence=[
            f"Local SER model observed a possible {prediction.emotion} vocal-expression pattern "
            f"(confidence {prediction.confidence:.2f})."
        ],
    )


def fuse_evidence(
    verbal: VerbalAssessment,
    acoustic: AcousticAssessment,
    recent_turns: list[ConversationTurnContext],
    gemini: GeminiEmotionInterpretation | None,
    language: str,
    cfg: EmotionConfig,
    ser: SERAssessment | None = None,
) -> EmotionCueObservation:
    """Compatibility entry point for the source-aware fusion component."""
    from apps.agent.emotion.multimodal_fusion import MultimodalEmotionFusion

    return MultimodalEmotionFusion().fuse(
        verbal=verbal,
        acoustic=acoustic,
        recent_turns=recent_turns,
        gemini=gemini,
        language=language,
        config=cfg,
        ser=ser,
    )
