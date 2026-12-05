"""Main orchestration component for V3.2 Emotion Intelligence Engine."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.baseline_manager import AcousticBaselineManager
from apps.agent.emotion.emotion_config import EmotionConfig
from apps.agent.emotion.emotion_context import prepare_context
from apps.agent.emotion.emotion_evidence import (
    AcousticAssessment,
    SERAssessment,
    VerbalAssessment,
    evaluate_acoustic,
    evaluate_ser,
    evaluate_verbal,
)
from apps.agent.emotion.emotion_models import (
    EmotionAnalysisInput,
    EmotionCueObservation,
    GeminiEmotionInterpretation,
    PriorEmotionCue,
)
from apps.agent.emotion.multimodal_fusion import MultimodalEmotionFusion
from apps.agent.emotion.ser_models import SERPrediction

logger = logging.getLogger("mindcare-emotion")

EmotionAnalyzer = Callable[[str], Awaitable[GeminiEmotionInterpretation]]


class EmotionIntelligenceEngine:
    """Combines verbal, acoustic, and contextual evidence conservatively."""

    def __init__(
        self,
        analyze: EmotionAnalyzer | None = None,
        config: EmotionConfig | None = None,
        baseline_manager: AcousticBaselineManager | None = None,
    ) -> None:
        self._analyze = analyze
        self._cfg = config or EmotionConfig()
        self._baseline_manager = baseline_manager or AcousticBaselineManager()
        self._fusion = MultimodalEmotionFusion()
        self.provider_failures = 0
        self.provider_timeouts = 0

    def clear_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        child_profile_id: int | None = None,
    ) -> None:
        self._baseline_manager.reset_session(
            session_id, user_id=user_id, child_profile_id=child_profile_id
        )

    async def evaluate(self, payload: EmotionAnalysisInput) -> EmotionCueObservation:
        """Evaluate a turn safely; never raises and falls back to local analysis on error."""
        try:
            return await self._evaluate_impl(payload)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("emotion evaluation fallback: %s", type(error).__name__)
            return EmotionCueObservation(
                possible_state="uncertain",
                confidence=0.0,
                evidence_strength="none",
                uncertainty="high",
                requires_clarification=True,
                analysis_quality="insufficient",
                language=payload.transcript.language or "en",
            )

    async def _evaluate_impl(self, payload: EmotionAnalysisInput) -> EmotionCueObservation:
        text = (payload.transcript.text or "").strip()
        language = (payload.transcript.language or "en").strip() or "en"
        recent_turns = prepare_context(
            payload.session_id, payload.recent_turns, max_turns=self._cfg.max_recent_turns
        )

        # Reject malformed/non-acoustic observations defensively.
        acoustic_obs = payload.acoustic_observations
        if acoustic_obs is not None and acoustic_obs.analysis_type != "acoustic_observation":
            acoustic_obs = None

        baseline = self._baseline_manager.get_baseline(
            payload.session_id,
            user_id=payload.user_id,
            child_profile_id=payload.child_profile_id,
        )
        acoustic_eval = evaluate_acoustic(
            acoustic_obs,
            baseline.observation if baseline is not None else None,
            self._cfg,
            baseline_scope=baseline.scope if baseline is not None else "session",
        )
        if acoustic_obs is not None:
            self._baseline_manager.record(
                payload.session_id,
                acoustic_obs,
                user_id=payload.user_id,
                child_profile_id=payload.child_profile_id,
            )

        verbal_eval = evaluate_verbal(text, language=language)
        ser_eval = evaluate_ser(
            payload.ser_prediction,
            self._cfg,
            blocked=(
                verbal_eval.ser_blocked
                or language.lower() not in ("en", "english")
                or not acoustic_eval.available
                or acoustic_eval.quality != "good"
            ),
        )

        gemini_res: GeminiEmotionInterpretation | None = None
        if self._analyze is not None and text and not verbal_eval.corrected:
            gemini_res = await self._call_provider(
                text=text,
                language=language,
                acoustic_obs=acoustic_obs,
                acoustic=acoustic_eval,
                verbal=verbal_eval,
                ser=ser_eval,
                ser_prediction=payload.ser_prediction,
                recent_turns=[{"speaker": t.speaker, "text": t.text} for t in recent_turns],
                prior_emotion_cue=payload.prior_emotion_cue,
            )

        obs = self._fusion.fuse(
            verbal=verbal_eval,
            acoustic=acoustic_eval,
            recent_turns=recent_turns,
            gemini=gemini_res,
            language=language,
            config=self._cfg,
            ser=ser_eval,
            acoustic_observation=acoustic_obs,
            ser_prediction=payload.ser_prediction,
            source_turn_id=payload.source_turn_id,
            prior_emotion_cue=payload.prior_emotion_cue,
            has_transcript=bool(text),
        )
        obs.session_id = payload.session_id
        obs.source_turn_id = payload.source_turn_id
        return obs

    async def _call_provider(
        self,
        *,
        text: str,
        language: str,
        acoustic_obs: AcousticObservation | None,
        acoustic: AcousticAssessment,
        verbal: VerbalAssessment,
        ser: SERAssessment,
        ser_prediction: SERPrediction | None,
        recent_turns: list[dict[str, str]],
        prior_emotion_cue: PriorEmotionCue | None,
    ) -> GeminiEmotionInterpretation | None:
        if self._analyze is None:
            return None
        request_data = {
            "transcript": {"text": text[:500], "language": language},
            "verbal_evidence": {
                "possible_state": verbal.state,
                "explicit_self_report": verbal.explicit_self_report,
                "child_correction": verbal.corrected,
                "denied_state": verbal.denied_state,
                "negated_or_past": verbal.negated_or_past,
                "evidence": verbal.evidence[:4],
                "valence": verbal.valence,
                "arousal": verbal.arousal,
            },
            "acoustic_summary": (
                {
                    "duration_ms": acoustic_obs.duration_ms,
                    "speech_duration_ms": acoustic_obs.speech_duration_ms,
                    "rms_energy_mean": acoustic_obs.rms_energy_mean,
                    "pitch_std_hz": acoustic_obs.pitch_std_hz,
                    "pause_count": acoustic_obs.pause_count,
                    "analysis_quality": acoustic_obs.analysis_quality,
                    "vocal_activation": acoustic.vocal_activation,
                }
                if acoustic_obs is not None and acoustic.available
                else None
            ),
            "ser_prediction": (
                {
                    "possible_state": ser.state if ser.available else None,
                    "confidence": ser.confidence if ser.available else None,
                    "eligible_as_supporting_evidence": ser.available,
                    "uncertainty": (
                        "low" if ser.available else "high"
                    ),
                }
                if ser_prediction is not None
                else None
            ),
            "recent_turns": recent_turns,
            "prior_emotion_cue": (
                prior_emotion_cue.model_dump(mode="json")
                if prior_emotion_cue is not None
                else None
            ),
            "preliminary_conflicts": (
                [
                    "SER differs from an explicit child statement."
                ]
                if (
                    ser.available
                    and verbal.explicit_self_report
                    and ser.state is not None
                    and ser.state != "uncertain"
                    and (
                        ser.state == verbal.denied_state
                        if verbal.denied_state is not None
                        else ser.state != verbal.state
                    )
                )
                else []
            ),
        }
        try:
            raw = await asyncio.wait_for(
                self._analyze(json.dumps(request_data, ensure_ascii=False)),
                timeout=self._cfg.provider_timeout_s,
            )
            return GeminiEmotionInterpretation.model_validate(raw)
        except asyncio.TimeoutError:
            self.provider_timeouts += 1
            logger.warning("emotion provider timed out; using local fallback")
            return None
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.provider_failures += 1
            logger.warning("emotion provider failed (%s); using local fallback", type(error).__name__)
            return None
