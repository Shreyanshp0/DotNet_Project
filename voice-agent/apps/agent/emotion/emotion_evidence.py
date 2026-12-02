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

_NEGATION_PREFIX = r"(?:not|never|don't|do not|didn't|am not|i'm not|isn't|nahi|nahin|नहीं|मत)"

_CORRECTION_PATTERNS = (
    re.compile(r"\b(?:no,?\s*)?(?:i(?:'m| am)\s+not|i\s+don'?t\s+feel)\s+(?:sad|upset|angry|frustrated|worried|nervous|scared|anxious)\b", re.I),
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
        re.compile(r"\b(?:feel(?:ing)?\s+(?:really\s+)?(?:low|sad|down|lonely)|want\s+to\s+cry|miss\s+my)\b", re.I),
        re.compile(r"(?:उदास|दुखी|रोने\s+का\s+मन|अकेला\s+लग|मन\s+नहीं\s+लग|दिल\s+भारी)", re.I),
        re.compile(r"\b(?:udaas|dukhi|rona\s+aa\s+raha|akela\s+lag|mann?\s+nahi\s+lag|kuch\s+acha\s+nahi\s+lag|mood\s+kharab)\b", re.I),
    ),
    "frustration": (
        re.compile(r"\b(?:can'?t\s+do\s+this|cannot\s+do\s+it|tried\s+so\s+many\s+times|so\s+annoying|giving\s+up|frustrated)\b", re.I),
        re.compile(r"(?:परेशान|हो\s+नहीं\s+रहा|थक\s+गया|थक\s+गई|दिमाग\s+खराब|तंग\s+आ\s+गया)", re.I),
        re.compile(r"\b(?:pareshan|nahi\s+ho\s+raha|thak\s+gaya|dimag\s+kharab|tang\s+aa\s+gaya|pak\s+gaya)\b", re.I),
    ),
    "nervousness": (
        re.compile(r"\b(?:scared\s+about|nervous|worried\s+about|afraid\s+of|anxious\s+about)\b", re.I),
        re.compile(r"(?:डर\s+लग\s+रहा|चिंता\s+हो\s+रही|घबराहट|बेचैन)", re.I),
        re.compile(r"\b(?:darr?\s+lag\s+raha|tension\s+ho\s+rahi|ghabrahat|bechain)\b", re.I),
    ),
    "excitement": (
        re.compile(r"\b(?:i\s+won|we\s+won|so\s+excited|can'?t\s+wait|best\s+day|yay)\b", re.I),
        re.compile(r"(?:बहुत\s+खुश|मज़ा\s+आ\s+गया|जीत\s+गया|जीत\s+गई)", re.I),
        re.compile(r"\b(?:bahut\s+khush|maza\s+aa\s+gaya|jeet\s+gaya)\b", re.I),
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
            )

    for pat in _REFUSAL_PATTERNS:
        if pat.search(cleaned):
            return VerbalAssessment(
                state="uncertain",
                confidence=0.25,
                evidence=["Child indicated they do not want to talk about this right now."],
            )

    if _QUESTION_ABOUT_EMOTION.search(cleaned):
        return VerbalAssessment(
            state="neutral",
            confidence=0.55,
            evidence=["Utterance is a general question about emotions rather than a personal state."],
            negated_or_past=True,
        )

    if _PAST_MARKERS.search(cleaned) and not _PRESENT_ANCHORS.search(cleaned):
        return VerbalAssessment(
            state="uncertain",
            confidence=0.30,
            evidence=["Utterance describes a past event rather than current emotional state."],
            negated_or_past=True,
        )

    # Check for explicit negation of emotion words
    if re.search(rf"\b{_NEGATION_PREFIX}\s+(?:sad|happy|angry|frustrated|worried|nervous|scared|excited|udaas|pareshan)\b", cleaned, re.I):
        return VerbalAssessment(
            state="neutral",
            confidence=0.50,
            evidence=["Emotion term appears in a negated phrase."],
            negated_or_past=True,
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
) -> AcousticAssessment:
    if obs is None or obs.analysis_quality == "insufficient":
        return AcousticAssessment(available=False, quality="insufficient")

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
    if baseline is not None and baseline.analysis_quality in ("good", "partial"):
        if (
            obs.rms_energy_mean is not None
            and baseline.rms_energy_mean is not None
            and baseline.rms_energy_mean > 1e-6
        ):
            delta = (obs.rms_energy_mean - baseline.rms_energy_mean) / baseline.rms_energy_mean
            if abs(delta) >= cfg.energy_delta_ratio:
                direction = "higher" if delta > 0 else "lower"
                notes.append(f"Voice energy was {direction} than the session's earlier baseline.")
                if delta <= -cfg.energy_delta_ratio:
                    flat_or_low_affect = True

        if (
            obs.pitch_std_hz is not None
            and baseline.pitch_std_hz is not None
            and baseline.pitch_std_hz > 1.0
        ):
            if obs.pitch_std_hz <= 0.65 * baseline.pitch_std_hz:
                flat_or_low_affect = True
                notes.append("Pitch variation was flatter than the session's earlier baseline.")

        if (
            obs.speaking_rate_wpm is not None
            and baseline.speaking_rate_wpm is not None
            and baseline.speaking_rate_wpm > 0
        ):
            r_delta = (obs.speaking_rate_wpm - baseline.speaking_rate_wpm) / baseline.speaking_rate_wpm
            if abs(r_delta) >= cfg.speech_rate_delta_ratio:
                direction = "faster" if r_delta > 0 else "slower"
                notes.append(f"Speaking rate was {direction} than the session's earlier baseline.")

    if not notes:
        notes.append(f"Acoustic observation available (quality: {obs.analysis_quality}).")

    return AcousticAssessment(
        available=True,
        is_silent=False,
        evidence=notes[: cfg.max_evidence_items],
        quality=obs.analysis_quality,
        flat_or_low_affect=flat_or_low_affect,
    )


def fuse_evidence(
    verbal: VerbalAssessment,
    acoustic: AcousticAssessment,
    recent_turns: list[ConversationTurnContext],
    gemini: GeminiEmotionInterpretation | None,
    language: str,
    cfg: EmotionConfig,
) -> EmotionCueObservation:
    """Conservatively fuse verbal, acoustic, contextual, and optional Gemini evidence."""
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
            contextual=contextual_notes[: cfg.max_evidence_items],
        ),
        conflicting_evidence=conflicts[: cfg.max_evidence_items],
        uncertainty=uncertainty,
        requires_clarification=requires_clarification,
        analysis_quality=quality,
        language=language,
    )
