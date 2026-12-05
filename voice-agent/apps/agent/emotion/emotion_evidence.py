"""Verbal, acoustic, and contextual evidence evaluation and conservative fusion."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.emotion_config import EmotionConfig
from apps.agent.emotion.emotion_models import (
    ConversationTurnContext,
    EmotionAnalysisQuality,
    EmotionCueObservation,
    EvidenceBundle,
    EvidenceStrength,
    GeminiEmotionInterpretation,
    PossibleState,
    UncertaintyLevel,
)
from apps.agent.emotion.ser_models import SERPrediction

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


@dataclass
class AcousticAssessment:
    available: bool = False
    is_silent: bool = False
    evidence: list[str] = field(default_factory=list)
    quality: str = "insufficient"
    flat_or_low_affect: bool = False


def evaluate_verbal(text: str, language: str = "en") -> VerbalAssessment:
    cleaned = (text or "").strip()
    if not cleaned:
        return VerbalAssessment(state="uncertain", confidence=0.0)

    for pat in _CORRECTION_PATTERNS:
        if pat.search(cleaned):
            return VerbalAssessment(
                state="neutral",
                confidence=0.60,
                evidence=["Child explicitly clarified or corrected an earlier interpretation."],
                corrected=True,
                explicit_self_report=True,
                ser_blocked=True,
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
            state="neutral",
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
            state="neutral",
            confidence=0.50,
            evidence=["Emotion term appears in a negated phrase."],
            negated_or_past=True,
            explicit_self_report=True,
            ser_blocked=True,
        )

    if _SELF_REPORT_NEUTRAL.search(cleaned):
        return VerbalAssessment(
            state="neutral",
            confidence=0.58,
            evidence=["Child explicitly described their current state as okay."],
            explicit_self_report=True,
        )

    is_sarcastic_candidate = any(pat.search(cleaned) for pat in _SARCASTIC_POSITIVE_PATTERNS)

    for state, patterns in _CUE_PATTERNS.items():
        for pat in patterns:
            if pat.search(cleaned):
                return VerbalAssessment(
                    state=state,
                    confidence=0.62,
                    evidence=[f"Verbal phrasing suggests possible {state} ({language})."],
                    sarcastic_candidate=is_sarcastic_candidate,
                    explicit_self_report=True,
                )

    # Ordinary non-empty utterance with no emotional cue
    if len(cleaned.split()) >= 3:
        return VerbalAssessment(
            state="neutral",
            confidence=0.52,
            evidence=["Ordinary conversational statement with no explicit emotional cue."],
            sarcastic_candidate=is_sarcastic_candidate,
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
            delta = (current_energy - baseline_energy) / baseline_energy
            if abs(delta) >= cfg.energy_delta_ratio:
                direction = "higher" if delta > 0 else "lower"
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
            r_delta = (obs.speaking_rate_wpm - baseline.speaking_rate_wpm) / baseline.speaking_rate_wpm
            if abs(r_delta) >= cfg.speech_rate_delta_ratio:
                direction = "faster" if r_delta > 0 else "slower"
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

    return AcousticAssessment(
        available=True,
        is_silent=False,
        evidence=notes[: cfg.max_evidence_items],
        quality=obs.analysis_quality,
        flat_or_low_affect=flat_or_low_affect,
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
    """Conservatively fuse verbal, acoustic, contextual, and optional model evidence."""
    ser = ser or SERAssessment()
    conflicts: list[str] = []
    contextual_notes: list[str] = []
    if recent_turns:
        contextual_notes.append(f"Used {len(recent_turns)} recent session turn(s) for continuity.")

    # 1. Explicit child correction always takes precedence.
    if verbal.corrected or (gemini is not None and gemini.child_corrected_earlier_cue):
        return EmotionCueObservation(
            possible_state="neutral",
            confidence=0.60,
            evidence_strength="moderate",
            evidence=EvidenceBundle(
                verbal=verbal.evidence or ["Child corrected an earlier interpretation."],
                acoustic=acoustic.evidence,
                contextual=contextual_notes,
            ),
            conflicting_evidence=[],
            uncertainty="low",
            requires_clarification=False,
            analysis_quality="usable",
            language=language,
        )

    state: PossibleState = verbal.state
    confidence = verbal.confidence
    verbal_notes = list(verbal.evidence)
    requires_clarification = state not in ("neutral",)
    ser_notes = list(ser.evidence)

    # 2. Incorporate optional Gemini interpretation with deterministic safety/negation guards.
    if gemini is not None:
        if gemini.is_negated_or_past and not verbal.negated_or_past:
            conflicts.append("Model flagged negation or past-tense context.")
            state = "uncertain"
            confidence = min(confidence, 0.35)
        elif verbal.negated_or_past and gemini.possible_state not in ("neutral", "uncertain"):
            conflicts.append("Negation or past-tense phrasing conflicts with emotional label.")
            state = "uncertain"
            confidence = 0.30
        elif gemini.possible_state == "uncertain" and state == "neutral":
            # Respect model uncertainty (e.g. sarcasm/ambiguity) over default neutral fallback
            state = "uncertain"
            confidence = min(confidence, gemini.confidence)
            if gemini.verbal_evidence:
                verbal_notes = list(gemini.verbal_evidence)
        elif gemini.possible_state != "uncertain":
            if state in ("uncertain", "neutral") and gemini.confidence >= 0.45:
                state = gemini.possible_state
                confidence = min(cfg.max_confidence, gemini.confidence)
                verbal_notes = list(gemini.verbal_evidence) or verbal_notes
                contextual_notes = list(gemini.contextual_evidence) or contextual_notes
            elif state == gemini.possible_state:
                confidence = min(cfg.max_confidence, max(confidence, gemini.confidence))
                if gemini.verbal_evidence:
                    verbal_notes = list(gemini.verbal_evidence)
            else:
                conflicts.append(
                    f"Heuristic ({state}) and conversational model ({gemini.possible_state}) differed."
                )
                confidence = min(confidence, 0.38)
                state = "uncertain"

    # SER can support an explicit statement, but cannot contradict or overrule it.
    if ser.available and ser.state is not None:
        if verbal.explicit_self_report:
            if ser.state != verbal.state:
                conflicts.append(
                    "SER differed from the child's explicit statement; the verbal statement was kept."
                )
                confidence = max(
                    cfg.uncertain_threshold + 0.05,
                    confidence - cfg.ser_conflict_penalty,
                )
        elif state in ("uncertain", "neutral") and verbal.state in ("uncertain", "neutral"):
            state = ser.state
            confidence = min(
                cfg.ser_state_confidence_cap,
                ser.confidence * cfg.ser_reliability_weight,
            )
            requires_clarification = state != "neutral" or verbal.state == "uncertain"
        elif ser.state != state:
            conflicts.append("SER and conversational evidence differed; the result was made uncertain.")
            state = "uncertain"
            confidence = min(confidence, cfg.ser_state_confidence_cap)
            requires_clarification = True

    # 3. Check acoustic consistency and sarcasm/self-mockery cues.
    possible_sarcasm = bool(gemini is not None and gemini.possible_sarcasm) or (
        verbal.sarcastic_candidate and acoustic.flat_or_low_affect
    )
    if possible_sarcasm:
        conflicts.append("Verbal phrasing and delivery/context suggest possible sarcasm or self-mockery.")
        if state in ("excitement", "neutral"):
            state = "uncertain"
            confidence = min(confidence, 0.38)
            requires_clarification = True

    if acoustic.available and acoustic.is_silent and state in ("excitement", "frustration", "sadness", "nervousness"):
        conflicts.append("Verbal cue present but audio segment had no detected speech.")
        confidence = min(confidence, 0.38)
        state = "uncertain"

    if not acoustic.available and state not in ("neutral", "uncertain"):
        # Slightly more conservative when acoustic data is unavailable.
        confidence = min(confidence, 0.68)

    confidence = min(cfg.max_confidence, max(0.0, confidence))

    if confidence < cfg.uncertain_threshold and state != "neutral":
        state = "uncertain"
        requires_clarification = True

    if state == "uncertain":
        strength: EvidenceStrength = "weak" if (verbal_notes or acoustic.evidence) else "none"
        uncertainty: UncertaintyLevel = "high"
        quality: EmotionAnalysisQuality = "limited" if (verbal_notes or acoustic.available) else "insufficient"
        requires_clarification = True
    else:
        if confidence >= cfg.strong_strength_threshold and acoustic.available and not conflicts:
            strength = "strong"
            uncertainty = "low"
        elif confidence >= cfg.moderate_strength_threshold:
            strength = "moderate"
            uncertainty = "moderate"
        else:
            strength = "weak"
            uncertainty = "high"
        quality = "usable"

    return EmotionCueObservation(
        possible_state=state,
        possible_sarcasm=possible_sarcasm,
        confidence=round(confidence, 3),
        evidence_strength=strength,
        evidence=EvidenceBundle(
            verbal=verbal_notes[: cfg.max_evidence_items],
            acoustic=acoustic.evidence[: cfg.max_evidence_items],
            ser=ser_notes[: cfg.max_evidence_items],
            contextual=contextual_notes[: cfg.max_evidence_items],
        ),
        conflicting_evidence=conflicts[: cfg.max_evidence_items],
        uncertainty=uncertainty,
        requires_clarification=requires_clarification,
        analysis_quality=quality,
        language=language,
    )
