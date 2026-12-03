"""Background turn analysis for MindCare voice calls (non-clinical, evidence-grounded)."""

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.emotion_engine import EmotionIntelligenceEngine
from apps.agent.emotion.emotion_models import (
    ConversationTurnContext,
    EmotionAnalysisInput,
    EmotionCueObservation,
    TranscriptInput,
)
from apps.agent.emotion.response_adapter import adapt_response_guidance
from apps.agent.emotion.telemetry import EmotionTelemetry
from apps.agent.mindcare_client import AgentMode, MindCareApiClient, VoiceSessionMetadata

logger = logging.getLogger("mindcare-voice-agent")

MAX_RETRY_TURNS = 10


class MindCareObservation(BaseModel):
    observation: str = Field(max_length=200)
    evidence: str = Field(max_length=200)


class MindCareTurnAnalysis(BaseModel):
    intent_category: Literal[
        "emotional_check_in",
        "activity_guidance",
        "parenting_question",
        "action_plan_help",
        "support_request",
        "general_chat",
    ] = "general_chat"
    detected_language: Literal["english", "hindi", "hinglish"] = "english"
    conversational_signals: list[str] = Field(default_factory=list, max_length=5)
    explicit_support_request: bool = False
    needs_follow_up: bool = False
    observations: list[MindCareObservation] = Field(default_factory=list, max_length=4)


VoiceAnalyzer = Callable[[str], Awaitable[MindCareTurnAnalysis]]


@dataclass(frozen=True)
class VoiceTurn:
    id: str
    text: str
    agent_said: str


def verify_observations(
    observations: list[MindCareObservation], transcript: str
) -> list[MindCareObservation]:
    """Keep only observations whose evidence appears verbatim in the transcript."""
    lowered = (transcript or "").lower()
    verified: list[MindCareObservation] = []
    for obs in observations:
        ev = obs.evidence.strip()
        if ev and ev.lower() in lowered:
            verified.append(obs)
    return verified


class MindCareVoiceIntelligence:
    """Queues and processes caller turns asynchronously without delaying TTS/LLM."""

    def __init__(
        self,
        analyze: VoiceAnalyzer | None,
        api_client: MindCareApiClient | None,
        session_id: str,
        mode: AgentMode,
        on_update: Callable[[dict], None] | None = None,
        emotion_engine: EmotionIntelligenceEngine | None = None,
    ) -> None:
        self._analyze = analyze
        self._api = api_client
        self._session_id = session_id
        self._mode = mode
        self._on_update = on_update
        self._emotion_engine = emotion_engine if mode == "child_buddy" else None
        self._queue: asyncio.Queue[VoiceTurn] = asyncio.Queue()
        self._worker: asyncio.Task | None = None
        self._retry: list[VoiceTurn] = []
        self._recent_turns: deque[ConversationTurnContext] = deque(maxlen=4)
        self._recorded_turn_ids: deque[str] = deque(maxlen=128)
        self._submitted_turn_ids: deque[str] = deque(maxlen=128)
        self._suggested_activities: deque[str] = deque(maxlen=6)
        self._corrected_recently = False
        self.telemetry = EmotionTelemetry(session_id=session_id)
        self.latest_signals: list[str] = []
        self.explicit_support_request = False
        self.needs_follow_up = False
        self.latest_acoustic_observation: AcousticObservation | None = None
        self.latest_emotion_cue: EmotionCueObservation | None = None
        self.emotion_history: deque[EmotionCueObservation] = deque(maxlen=4)

    def note_suggested_activity(self, activity_name: str) -> None:
        if activity_name and activity_name not in self._suggested_activities:
            self._suggested_activities.append(activity_name)

    def get_active_emotion_cue(self) -> EmotionCueObservation | None:
        cue = self.latest_emotion_cue
        if cue is None or self._corrected_recently:
            return None
        if cue.session_id and cue.session_id != self._session_id:
            self.latest_emotion_cue = None
            return None
        if cue.is_expired():
            self.telemetry.expired_cues += 1
            self.latest_emotion_cue = None
            return None
        return cue

    def record_acoustic_observation(
        self, turn_id: str, observation: AcousticObservation
    ) -> None:
        """Keep the latest acoustic observation in transient session state only (no DB/emotion)."""
        self.latest_acoustic_observation = observation

    async def start(self) -> None:
        self._worker = asyncio.create_task(self._run())

    async def record(self, turn_id: str, speaker: str, text: str, language: str) -> None:
        if self._api is None or not (text or "").strip():
            return
        if turn_id and turn_id in self._recorded_turn_ids:
            return
        if turn_id:
            self._recorded_turn_ids.append(turn_id)
        try:
            await self._api.persist_turn(
                self._session_id, self._mode, speaker, text, language, client_message_id=turn_id
            )
        except Exception as error:
            logger.warning("persist_turn failed: %s", type(error).__name__)

    def submit(self, turn: VoiceTurn) -> None:
        if turn.id and turn.id in self._submitted_turn_ids:
            return
        if turn.id:
            self._submitted_turn_ids.append(turn.id)
        self._queue.put_nowait(turn)

    def guidance(self) -> str:
        notes: list[str] = []
        if self.explicit_support_request:
            notes.append(
                "The caller explicitly asked for support; acknowledge warmly and encourage connecting with a trusted adult or parent."
                if self._mode == "child_buddy"
                else "The parent asked for support; offer calm, practical next steps."
            )
        elif self.latest_signals:
            notes.append(f"Recent conversational signals: {', '.join(self.latest_signals[:3])}.")
        if self._mode == "child_buddy":
            tone = adapt_response_guidance(
                self.get_active_emotion_cue(),
                session_id=self._session_id,
                corrected_recently=self._corrected_recently,
                emotion_history=list(self.emotion_history),
            )
            if tone:
                notes.append(tone)
            cue = self.get_active_emotion_cue()
            if cue is not None:
                sarc = " (possible sarcasm/self-mockery)" if cue.possible_sarcasm else ""
                notes.append(
                    f"Observed voice/tone cue: {cue.possible_state}{sarc}, confidence={cue.confidence:.2f}, uncertainty={cue.uncertainty}."
                )
            elif self.latest_acoustic_observation is not None and self.latest_acoustic_observation.analysis_quality != "insufficient":
                notes.append(
                    f"Acoustic snapshot: duration={int(self.latest_acoustic_observation.duration_ms)}ms, "
                    f"energy={self.latest_acoustic_observation.rms_energy_mean}, pitch_std={self.latest_acoustic_observation.pitch_std_hz}."
                )
            if self._suggested_activities:
                notes.append(
                    f"Avoid repeating recently suggested activities: {', '.join(self._suggested_activities)}."
                )
            cue = self.get_active_emotion_cue()
            if cue is not None:
                sarc_note = " (possible sarcasm/self-mockery)" if cue.possible_sarcasm else ""
                notes.append(
                    f"Observed voice/tone cue: {cue.possible_state}{sarc_note}, confidence={cue.confidence:.2f}, uncertainty={cue.uncertainty}."
                )
            elif self.latest_acoustic_observation is not None:
                notes.append(
                    f"Observed acoustic measurement: quality={self.latest_acoustic_observation.analysis_quality}, "
                    f"energy={self.latest_acoustic_observation.rms_energy_mean}, pitch_std={self.latest_acoustic_observation.pitch_std_hz}."
                )
        return "\n".join(notes)

    def snapshot(self) -> dict:
        return {
            "mode": self._mode,
            "signals": self.latest_signals[-5:],
            "explicit_support_request": self.explicit_support_request,
            "needs_follow_up": self.needs_follow_up,
        }

    async def close(self, timeout: float = 5.0, metadata: VoiceSessionMetadata | None = None) -> None:
        if self._worker is not None:
            try:
                await asyncio.wait_for(self._drain(), timeout)
            except (asyncio.TimeoutError, Exception) as error:
                logger.warning("voice intelligence drain skipped: %s", type(error).__name__)
            self._worker.cancel()
        self.latest_emotion_cue = None
        self.latest_acoustic_observation = None
        self._recent_turns.clear()
        if self._emotion_engine is not None:
            self._emotion_engine.clear_session(self._session_id)
        if self._api is not None:
            await self._api.close_session(self._session_id, metadata=metadata)

    async def _drain(self) -> None:
        await self._queue.join()
        if self._retry:
            turns, self._retry = self._retry, []
            await self._process(turns)

    async def _run(self) -> None:
        while True:
            batch = [await self._queue.get()]
            while not self._queue.empty():
                batch.append(self._queue.get_nowait())
            turns, self._retry = self._retry + batch, []
            try:
                await self._process(turns)
            except Exception as error:
                logger.warning("voice turn analysis failed: %s", type(error).__name__)
                self._retry = turns[-MAX_RETRY_TURNS:]
            finally:
                for _ in batch:
                    self._queue.task_done()

    async def _process(self, batch: list[VoiceTurn]) -> None:
        caller_text = "\n".join(turn.text for turn in batch)
        detected_language = "english"

        if self._analyze is not None:
            payload = json.dumps(
                {
                    "mode": self._mode,
                    "agent_said_before": batch[0].agent_said,
                    "caller_new_message": caller_text,
                },
                ensure_ascii=False,
            )
            result = await self._analyze(payload)
            detected_language = result.detected_language
            verified = verify_observations(result.observations, caller_text)

            self.latest_signals = list(result.conversational_signals[:5])
            self.explicit_support_request = result.explicit_support_request
            self.needs_follow_up = result.needs_follow_up

            if self._api is not None:
                await self._api.send_turn_analysis(
                    self._session_id,
                    {
                        "mode": self._mode,
                        "intentCategory": result.intent_category,
                        "detectedLanguage": result.detected_language,
                        "conversationalSignals": self.latest_signals,
                        "explicitSupportRequest": result.explicit_support_request,
                        "needsFollowUp": result.needs_follow_up,
                        "observations": [o.model_dump() for o in verified],
                    },
                )
            if self._on_update:
                self._on_update(self.snapshot())

        if self._emotion_engine is not None and self._mode == "child_buddy":
            recent = list(self._recent_turns)
            started = time.perf_counter()
            cue = await self._emotion_engine.evaluate(
                EmotionAnalysisInput(
                    session_id=self._session_id,
                    source_turn_id=batch[-1].id,
                    transcript=TranscriptInput(
                        text=caller_text, language=detected_language, is_final=True
                    ),
                    acoustic_observations=self.latest_acoustic_observation,
                    recent_turns=recent,
                )
            )
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            self.telemetry.emotion_processed += 1
            self.telemetry.provider_timeouts = self._emotion_engine.provider_timeouts
            self.telemetry.invalid_outputs = self._emotion_engine.provider_failures
            self.telemetry.record_stage("emotion", cue.possible_state, elapsed_ms)

            # Consume acoustic observation once so stale audio isn't reused on future turns.
            self.latest_acoustic_observation = None
            if any("corrected" in v.lower() for v in cue.evidence.verbal):
                self._corrected_recently = True
                self.latest_emotion_cue = None
            else:
                self._corrected_recently = False
                self.latest_emotion_cue = cue
                if cue.possible_sarcasm or cue.possible_state not in ("neutral", "uncertain"):
                    self.emotion_history.append(cue)

            for turn in batch:
                if turn.agent_said:
                    self._recent_turns.append(
                        ConversationTurnContext(
                            speaker="assistant", text=turn.agent_said, session_id=self._session_id
                        )
                    )
                self._recent_turns.append(
                    ConversationTurnContext(
                        speaker="child", text=turn.text, session_id=self._session_id
                    )
                )
