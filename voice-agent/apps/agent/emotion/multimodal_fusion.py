"""Source-aware fusion for transient, non-clinical emotion observations."""

from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.emotion_config import EmotionConfig
from apps.agent.emotion.emotion_evidence import (
    AcousticAssessment,
    SERAssessment,
    VerbalAssessment,
)
from apps.agent.emotion.emotion_models import (
    ConversationTurnContext,
    EmotionAnalysisQuality,
    EmotionConflict,
    EmotionCueObservation,
    EmotionEvidence,
    EvidenceBundle,
    EvidenceStrength,
    GeminiEmotionInterpretation,
    InterpretationStatus,
    PriorEmotionCue,
    PossibleState,
    UncertaintyLevel,
)
from apps.agent.emotion.ser_models import SERPrediction
from apps.agent.emotion.valence_arousal import ValenceArousalObservation


class MultimodalEmotionFusion:
    """Apply source-specific gates; never average uncalibrated confidence values."""

    def fuse(
        self,
        *,
        verbal: VerbalAssessment,
        acoustic: AcousticAssessment,
        recent_turns: list[ConversationTurnContext],
        gemini: GeminiEmotionInterpretation | None,
        language: str,
        config: EmotionConfig,
        ser: SERAssessment | None = None,
        acoustic_observation: AcousticObservation | None = None,
        ser_prediction: SERPrediction | None = None,
        source_turn_id: str | None = None,
        prior_emotion_cue: PriorEmotionCue | None = None,
        has_transcript: bool = True,
    ) -> EmotionCueObservation:
        ser = ser or SERAssessment()
        conflicts: list[EmotionConflict] = []
        conflict_notes: list[str] = []
        reasons: list[str] = []
        contextual_notes = (
            [f"Used {len(recent_turns)} recent session turn(s) as bounded context."]
            if recent_turns
            else []
        )
        if prior_emotion_cue is not None:
            contextual_notes.append("A prior tentative cue was supplied as secondary context.")

        gemini_grounded = self._gemini_is_grounded(gemini, config)
        evidence_sources = self._evidence_sources(
            verbal=verbal,
            acoustic=acoustic,
            recent_turns=recent_turns,
            gemini=gemini,
            gemini_grounded=gemini_grounded,
            ser=ser,
            acoustic_observation=acoustic_observation,
            ser_prediction=ser_prediction,
            source_turn_id=source_turn_id,
            has_transcript=has_transcript,
        )
        if verbal.corrected or (
            gemini_grounded
            and gemini is not None
            and gemini.child_corrected_earlier_cue
        ):
            reasons.append("The child's correction superseded any earlier inferred cue.")
            return self._result(
                state="uncertain",
                confidence=0.0,
                verbal=verbal,
                acoustic=acoustic,
                ser=ser,
                gemini=gemini,
                language=language,
                evidence_sources=evidence_sources,
                conflicts=conflicts,
                conflict_notes=conflict_notes,
                contextual_notes=contextual_notes,
                reasons=reasons,
                source_turn_id=source_turn_id,
                status="uncertain",
                uncertainty="high",
                quality="usable",
                requires_clarification=False,
                self_report_present=True,
                child_correction=True,
                gemini_grounded=False,
                valence_arousal=self._valence_arousal(
                    verbal=verbal,
                    acoustic=acoustic,
                    gemini=None,
                    config=config,
                    conflicted=False,
                ),
            )

        direct_report = verbal.explicit_self_report
        state: PossibleState = verbal.state
        confidence = verbal.confidence
        requires_clarification = state == "uncertain"

        if direct_report:
            state = verbal.state if verbal.denied_state is None else "uncertain"
            requires_clarification = False

            if verbal.denied_state is not None:
                for source, candidate in (
                    ("ser", ser.state if ser.available else None),
                    (
                        "gemini",
                        gemini.possible_state
                        if gemini is not None and gemini_grounded
                        else None,
                    ),
                ):
                    if candidate == verbal.denied_state:
                        self._add_conflict(
                            conflicts,
                            conflict_notes,
                            ["self_report", source],
                            "An inferred cue conflicted with the child's explicit denial; the denial was preserved.",
                            "self_report_precedence",
                        )

            for source, candidate in (
                ("ser", ser.state if ser.available else None),
                (
                    "gemini",
                    gemini.possible_state
                    if gemini is not None and gemini_grounded
                    else None,
                ),
            ):
                if (
                    candidate is not None
                    and candidate != "uncertain"
                    and state != "uncertain"
                    and candidate != state
                ):
                    self._add_conflict(
                        conflicts,
                        conflict_notes,
                        ["self_report", source],
                        "A model interpretation differed from the child's stated feeling; the statement was preserved.",
                        "self_report_precedence",
                    )

            if gemini_grounded and gemini is not None:
                dimension_conflict = (
                    verbal.valence is not None
                    and gemini.valence is not None
                    and verbal.valence * gemini.valence < 0
                ) or (
                    verbal.arousal is not None
                    and gemini.arousal is not None
                    and (verbal.arousal < 0.5) != (gemini.arousal < 0.5)
                )
                if dimension_conflict and not any(
                    conflict.sources == ["self_report", "gemini"]
                    for conflict in conflicts
                ):
                    self._add_conflict(
                        conflicts,
                        conflict_notes,
                        ["self_report", "gemini"],
                        "A contextual valence/arousal estimate differed from the child's explicit report; the report was preserved.",
                        "self_report_precedence",
                    )

            if conflicts:
                confidence = max(
                    config.uncertain_threshold,
                    confidence - config.interpretation_conflict_penalty,
                )
                reasons.append("Contradictory inferred evidence did not override the child's statement.")
        else:
            if gemini is not None:
                model_state = gemini.possible_state
                if model_state != "uncertain" and gemini_grounded:
                    if state == "uncertain":
                        state = model_state
                        confidence = min(
                            gemini.confidence, config.gemini_state_confidence_cap
                        )
                    elif state != model_state:
                        self._add_conflict(
                            conflicts,
                            conflict_notes,
                            ["verbal", "gemini"],
                            "Verbal and contextual interpretations differed; the result was left uncertain.",
                            "abstained",
                        )
                        state = "uncertain"
                        confidence = min(
                            config.ser_state_confidence_cap,
                            min(confidence, gemini.confidence),
                        )
                        requires_clarification = True
                elif gemini_grounded and gemini.is_negated_or_past and state != "uncertain":
                    self._add_conflict(
                        conflicts,
                        conflict_notes,
                        ["verbal", "gemini"],
                        "Contextual analysis flagged a possible negation or past-tense mismatch.",
                        "abstained",
                    )
                    state = "uncertain"
                    confidence = min(config.ser_state_confidence_cap, confidence)
                    requires_clarification = True

            if ser.available and ser.state is not None:
                if state == "uncertain":
                    reasons.append("SER was not used as a standalone emotion classifier.")
                elif ser.state != state:
                    self._add_conflict(
                        conflicts,
                        conflict_notes,
                        ["verbal", "ser"],
                        "SER and conversational evidence differed; the result was left uncertain.",
                        "abstained",
                    )
                    state = "uncertain"
                    confidence = min(config.ser_state_confidence_cap, confidence)
                    requires_clarification = True

            if (
                ser.available
                and gemini is not None
                and gemini_grounded
                and ser.state is not None
                and gemini.possible_state not in ("uncertain", ser.state)
                and state == "uncertain"
            ):
                self._add_conflict(
                    conflicts,
                    conflict_notes,
                    ["ser", "gemini"],
                    "SER and contextual interpretation disagreed.",
                    "abstained",
                )
            elif (
                ser.available
                and gemini is not None
                and gemini_grounded
                and ser.state is not None
                and gemini.possible_state not in ("uncertain", ser.state)
            ):
                self._add_conflict(
                    conflicts,
                    conflict_notes,
                    ["ser", "gemini"],
                    "SER and contextual interpretation disagreed.",
                    "abstained",
                )
                state = "uncertain"
                confidence = min(config.ser_state_confidence_cap, confidence)
                requires_clarification = True

        if (
            verbal.sarcastic_candidate
            and acoustic.flat_or_low_affect
            and state in ("excitement", "neutral")
        ):
            self._add_conflict(
                conflicts,
                conflict_notes,
                ["verbal", "acoustic"],
                "Positive phrasing and baseline-relative vocal delivery may not agree.",
                "reduced_certainty",
            )
            state = "uncertain"
            confidence = min(config.ser_state_confidence_cap, confidence)
            requires_clarification = True

        if acoustic.available and acoustic.is_silent and state not in ("neutral", "uncertain"):
            self._add_conflict(
                conflicts,
                conflict_notes,
                ["verbal", "acoustic"],
                "The audio segment contained no detected speech; vocal evidence was unavailable.",
                "reduced_certainty",
            )
            if not direct_report:
                state = "uncertain"
                confidence = min(config.ser_state_confidence_cap, confidence)
                requires_clarification = True

        if state == "uncertain":
            has_grounded_interpretation = (
                verbal.explicit_self_report
                or (
                    verbal.state != "uncertain"
                    and bool(verbal.evidence)
                )
                or verbal.sarcastic_candidate
                or (
                    gemini is not None
                    and gemini.possible_state != "uncertain"
                    and bool(gemini.verbal_evidence or gemini.contextual_evidence)
                    and not conflicts
                )
            )
            if conflicts:
                status = "conflicting"
                quality = "limited"
            elif has_grounded_interpretation:
                status = "uncertain"
                quality = "limited"
                reasons.append("Available evidence did not support a reliable interpretation.")
                requires_clarification = bool(
                    verbal.sarcastic_candidate
                    or (gemini is not None and gemini.requires_clarification)
                )
            else:
                status: InterpretationStatus = "insufficient"
                quality: EmotionAnalysisQuality = "insufficient"
                reasons.append("No usable emotion evidence was available.")
                requires_clarification = False
        elif conflicts:
            status = "conflicting"
            quality = "usable"
        elif direct_report:
            status = "supported"
            quality = "usable"
        else:
            status = "tentative"
            quality = "usable"

        if conflicts:
            uncertainty: UncertaintyLevel = "high" if not direct_report else "moderate"
        elif direct_report and state != "uncertain":
            uncertainty = "low"
        elif state == "uncertain":
            uncertainty = "high"
        else:
            uncertainty = "moderate"

        valence_arousal = self._valence_arousal(
            verbal=verbal,
            acoustic=acoustic,
            gemini=gemini,
            config=config,
            conflicted=bool(conflicts),
        )
        strength: EvidenceStrength
        if state == "uncertain":
            strength = "weak" if any(item.status == "available" for item in evidence_sources) else "none"
        elif confidence >= config.strong_strength_threshold and not conflicts:
            strength = "strong"
        elif confidence >= config.moderate_strength_threshold:
            strength = "moderate"
        else:
            strength = "weak"

        if direct_report and state != "uncertain":
            requires_clarification = False
        elif state == "uncertain":
            requires_clarification = requires_clarification or bool(conflicts)

        return self._result(
            state=state,
            confidence=min(config.max_confidence, max(0.0, confidence)),
            verbal=verbal,
            acoustic=acoustic,
            ser=ser,
            gemini=gemini,
            language=language,
            evidence_sources=evidence_sources,
            conflicts=conflicts,
            conflict_notes=conflict_notes,
            contextual_notes=contextual_notes,
            reasons=reasons,
            source_turn_id=source_turn_id,
            status=status,
            uncertainty=uncertainty,
            quality=quality,
            requires_clarification=requires_clarification,
            self_report_present=direct_report,
            child_correction=False,
            gemini_grounded=gemini_grounded,
            valence_arousal=valence_arousal,
            strength=strength,
        )

    @staticmethod
    def _add_conflict(
        conflicts: list[EmotionConflict],
        notes: list[str],
        sources: list[str],
        summary: str,
        resolution: str,
    ) -> None:
        if any(existing.sources == sources for existing in conflicts):
            return
        conflicts.append(
            EmotionConflict(
                sources=sources,
                summary=summary,
                resolution=resolution,
            )
        )
        notes.append(summary)

    @staticmethod
    def _gemini_is_grounded(
        gemini: GeminiEmotionInterpretation | None,
        config: EmotionConfig,
    ) -> bool:
        return bool(
            gemini is not None
            and gemini.confidence >= config.gemini_min_confidence
            and (gemini.verbal_evidence or gemini.contextual_evidence)
        )

    @staticmethod
    def _evidence_sources(
        *,
        verbal: VerbalAssessment,
        acoustic: AcousticAssessment,
        recent_turns: list[ConversationTurnContext],
        gemini: GeminiEmotionInterpretation | None,
        gemini_grounded: bool,
        ser: SERAssessment,
        acoustic_observation: AcousticObservation | None,
        ser_prediction: SERPrediction | None,
        source_turn_id: str | None,
        has_transcript: bool,
    ) -> list[EmotionEvidence]:
        evidence = [
            EmotionEvidence(
                source="acoustic",
                status="available" if acoustic.available else (
                    "rejected" if acoustic_observation is not None else "unavailable"
                ),
                quality=(
                    acoustic.quality
                    if acoustic.quality in ("good", "partial", "insufficient")
                    else "insufficient"
                ),
                summary=" ".join(acoustic.evidence)[:240] or None,
                source_id="acoustic-analyzer",
                source_turn_id=source_turn_id,
            ),
            EmotionEvidence(
                source="ser",
                status="available" if ser.available else (
                    "rejected"
                    if ser_prediction is not None and ser_prediction.quality == "good"
                    else "unavailable"
                ),
                quality=(
                    ser_prediction.quality
                    if ser_prediction is not None
                    else "insufficient"
                ),
                state=ser_prediction.emotion if ser_prediction is not None else None,
                summary=(
                    "Local SER prediction was accepted as supporting evidence."
                    if ser.available
                    else "Local SER was unavailable or failed an eligibility gate."
                ),
                confidence=(
                    ser_prediction.confidence
                    if ser_prediction is not None and ser_prediction.quality == "good"
                    else None
                ),
                confidence_kind=(
                    "model_score"
                    if ser_prediction is not None and ser_prediction.quality == "good"
                    else None
                ),
                source_id=ser_prediction.model_id if ser_prediction is not None else None,
                source_turn_id=source_turn_id,
            ),
            EmotionEvidence(
                source="verbal",
                status="available" if has_transcript else "unavailable",
                quality="good" if has_transcript else "insufficient",
                state=verbal.state if verbal.state != "uncertain" else None,
                summary=" ".join(verbal.evidence)[:240] or None,
                confidence=verbal.confidence if has_transcript else None,
                confidence_kind="heuristic" if has_transcript else None,
                source_id="local-verbal-rules",
                source_turn_id=source_turn_id,
            ),
            EmotionEvidence(
                source="gemini",
                status=(
                    "available"
                    if gemini_grounded
                    else "rejected" if gemini is not None else "unavailable"
                ),
                quality="good" if gemini_grounded else "insufficient",
                state=gemini.possible_state if gemini is not None else None,
                summary=(
                    "Structured contextual interpretation returned."
                    if gemini_grounded
                    else "Returned interpretation did not meet grounding/confidence requirements."
                    if gemini is not None
                    else "Contextual provider was unavailable."
                ),
                confidence=gemini.confidence if gemini is not None else None,
                confidence_kind="model_score" if gemini is not None else None,
                source_id="gemini-context",
                source_turn_id=source_turn_id,
            ),
            EmotionEvidence(
                source="self_report",
                status="available" if verbal.explicit_self_report else "unavailable",
                quality="good" if verbal.explicit_self_report else "not_applicable",
                state=(
                    verbal.state
                    if verbal.explicit_self_report and verbal.state != "uncertain"
                    else None
                ),
                summary=(
                    "The child explicitly stated, denied, or corrected a feeling."
                    if verbal.explicit_self_report
                    else None
                ),
                source_id="transcript-self-report",
                source_turn_id=source_turn_id,
            ),
            EmotionEvidence(
                source="context",
                status="available" if recent_turns else "unavailable",
                quality="good" if recent_turns else "not_applicable",
                summary=(
                    f"{len(recent_turns)} bounded recent turn(s) provided as secondary context."
                    if recent_turns
                    else None
                ),
                source_id="bounded-session-context",
                source_turn_id=source_turn_id,
            ),
        ]
        return evidence

    @staticmethod
    def _valence_arousal(
        *,
        verbal: VerbalAssessment,
        acoustic: AcousticAssessment,
        gemini: GeminiEmotionInterpretation | None,
        config: EmotionConfig,
        conflicted: bool,
    ) -> ValenceArousalObservation:
        valence = verbal.valence
        arousal = verbal.arousal
        valence_basis = "explicit_self_report" if valence is not None else None
        arousal_basis = "explicit_self_report" if arousal is not None else None

        if (
            not verbal.explicit_self_report
            and not verbal.corrected
            and gemini is not None
            and gemini.confidence >= config.gemini_min_confidence
            and bool(gemini.verbal_evidence or gemini.contextual_evidence)
        ):
            if valence is None and gemini.valence is not None:
                valence = gemini.valence
                valence_basis = "gemini_context"
            if arousal is None and gemini.arousal is not None:
                arousal = gemini.arousal
                arousal_basis = "gemini_context"

        if conflicted:
            uncertainty = "high"
        elif valence is not None and arousal is not None:
            uncertainty = "moderate"
        elif valence is not None or arousal is not None:
            uncertainty = "moderate"
        else:
            uncertainty = "high"

        return ValenceArousalObservation(
            valence=valence,
            arousal=arousal,
            valence_basis=valence_basis,
            arousal_basis=arousal_basis,
            vocal_activation=acoustic.vocal_activation,
            uncertainty=uncertainty,
        )

    @staticmethod
    def _result(
        *,
        state: PossibleState,
        confidence: float,
        verbal: VerbalAssessment,
        acoustic: AcousticAssessment,
        ser: SERAssessment,
        gemini: GeminiEmotionInterpretation | None,
        language: str,
        evidence_sources: list[EmotionEvidence],
        conflicts: list[EmotionConflict],
        conflict_notes: list[str],
        contextual_notes: list[str],
        reasons: list[str],
        source_turn_id: str | None,
        status: InterpretationStatus,
        uncertainty: UncertaintyLevel,
        quality: EmotionAnalysisQuality,
        requires_clarification: bool,
        self_report_present: bool,
        child_correction: bool,
        gemini_grounded: bool,
        valence_arousal: ValenceArousalObservation,
        strength: EvidenceStrength = "none",
    ) -> EmotionCueObservation:
        verbal_evidence = verbal.evidence or (
            list(gemini.verbal_evidence)
            if gemini is not None and gemini_grounded
            else []
        )
        contextual_evidence = (
            list(gemini.contextual_evidence)
            if gemini is not None and gemini_grounded
            else []
        )
        possible_sarcasm = not child_correction and (
            bool(
                gemini is not None
                and gemini_grounded
                and gemini.possible_sarcasm
            )
            or (verbal.sarcastic_candidate and acoustic.flat_or_low_affect)
        )
        return EmotionCueObservation(
            possible_state=state,
            possible_sarcasm=possible_sarcasm,
            confidence=round(confidence, 3),
            evidence_strength=strength,
            evidence=EvidenceBundle(
                verbal=verbal_evidence[:4],
                acoustic=acoustic.evidence[:4],
                ser=ser.evidence[:4],
                contextual=(contextual_evidence or contextual_notes)[:4],
            ),
            conflicting_evidence=conflict_notes[:4],
            uncertainty=uncertainty,
            requires_clarification=requires_clarification,
            analysis_quality=quality,
            language=language,
            source_turn_id=source_turn_id,
            interpretation_status=status,
            evidence_sources=evidence_sources,
            source_conflicts=conflicts[:4],
            uncertainty_reasons=reasons[:4],
            self_report_present=self_report_present,
            child_correction=child_correction,
            valence_arousal=valence_arousal,
        )
