"""MindCare conversational voice agent supporting Child Buddy and Parent Buddy modes."""

import logging
import re
import uuid
from collections.abc import AsyncIterable, AsyncIterator, Callable

from livekit import rtc
from livekit.agents import Agent, ModelSettings, llm

from apps.agent import mindcare_prompts, safety
from apps.agent.emotion.acoustic_analyzer import AsyncAcousticProcessor, BoundedAudioBuffer
from apps.agent.emotion.emotion_evidence import evaluate_verbal
from apps.agent.capabilities import (
    CapabilityRequest,
    CapabilityResult,
    CapabilityStatus,
    MainAIDecision,
    detect_capability_intent,
)
from apps.agent.language import Language, LanguageTracker
from apps.agent.memory import ConversationMemory
from apps.agent.mindcare_client import (
    AgentMode,
    MindCareApiClient,
    MindCareMemoryItem,
    MindCareSessionContext,
)
from apps.agent.mindcare_intelligence import MindCareVoiceIntelligence
from apps.agent.orchestrator import StubWorkerOrchestrator, WorkerOrchestratorProtocol
from apps.agent.planner import ContextAwarePlanner
from apps.agent.retrieval import Passages, Retriever, is_small_talk
from apps.agent.workflows import WorkflowEngine, WorkflowState
from apps.agent.worker.runtime import WorkerRuntimeService, _is_application_specific_text
from apps.agent.worker.schemas import (
    AuthenticatedUserContext,
    ConversationContextModel,
    LinkedChildContext,
    MainAgentRequest,
)
from packages.core.config import Settings

logger = logging.getLogger("mindcare-voice-agent")

# Parent requests for advice are answered from the report guidance in the session context.
_PARENT_ADVICE_RE = re.compile(
    r"\b(what\s+(?:should|can)\s+i\s+(?:not\s+)?(?:do|avoid|say)|what\s+not\s+to\s+(?:do|say)|"
    r"how\s+(?:can|should|do)\s+i\s+(?:help|support))\b",
    re.IGNORECASE,
)


def validate_agent_mode(mode: str, settings: Settings) -> AgentMode:
    allowed = {m.strip() for m in settings.mindcare_allowed_agent_modes.split(",") if m.strip()}
    if mode not in allowed or mode not in ("child_buddy", "parent_buddy"):
        raise ValueError(f"Unsupported or disallowed MindCare agent mode: {mode}")
    return mode  # type: ignore[return-value]


class MindCareAssistant(Agent):
    def __init__(
        self,
        settings: Settings,
        mode: AgentMode = "child_buddy",
        user_id: str = "",
        session_id: str = "",
        child_profile_id: int | None = None,
        api_client: MindCareApiClient | None = None,
        retrieve: Retriever | None = None,
        on_sources: Callable[[Passages], None] | None = None,
        intelligence: MindCareVoiceIntelligence | None = None,
        memory: ConversationMemory | None = None,
        on_text_fallback: Callable[[str], None] | None = None,
        orchestrator: WorkerOrchestratorProtocol | None = None,
        on_capability_result: Callable[[CapabilityResult], None] | None = None,
        acoustic_processor: AsyncAcousticProcessor | None = None,
        worker_runtime: WorkerRuntimeService | None = None,
        on_navigation: Callable[[str], None] | None = None,
        conversation_id: str | None = None,
        on_navigation_event: Callable[[dict], None] | None = None,
        on_approval_request: Callable[[dict], None] | None = None,
    ) -> None:
        validated_mode = validate_agent_mode(mode, settings)
        super().__init__(instructions=mindcare_prompts.instructions(validated_mode, settings))
        self._settings = settings
        self._mode: AgentMode = validated_mode
        self._user_id = user_id
        self._session_id = session_id
        self._child_profile_id = child_profile_id
        self._conversation_id = (
            conversation_id.strip()
            if isinstance(conversation_id, str) and conversation_id.strip() and conversation_id.strip().lower() != "default"
            else None
        )
        self._api = api_client
        self._retrieve = retrieve
        self._on_sources = on_sources
        self._intelligence = intelligence
        self._memory = memory
        self._on_text_fallback = on_text_fallback
        self._orchestrator: WorkerOrchestratorProtocol = orchestrator or StubWorkerOrchestrator()
        self._on_capability_result = on_capability_result
        self._workflow_engine = WorkflowEngine(self._orchestrator, api_client=api_client)
        self._planner = ContextAwarePlanner()
        self._last_search: tuple[str, Passages | None] | None = None
        self._language = LanguageTracker()
        self._stt_language: str | None = None
        self._session_context: MindCareSessionContext | None = None
        self._long_term_memories: list[MindCareMemoryItem] = []
        self._pending_confirmation_id: str | None = None
        self._pending_offer: str | None = None
        self._worker_runtime = worker_runtime
        self._on_navigation = on_navigation
        self._on_approval_request = on_approval_request
        self._pending_support_requests_count = 0
        self._on_navigation_event = on_navigation_event
        self._linked_children: list[LinkedChildContext] = []
        self._conversation_context: ConversationContextModel | None = None
        self._acoustic_processor = acoustic_processor
        self._audio_buffer = (
            BoundedAudioBuffer(max_duration_ms=acoustic_processor._cfg.max_buffer_duration_ms)
            if acoustic_processor is not None
            else None
        )

    @property
    def mode(self) -> AgentMode:
        return self._mode

    @property
    def language(self) -> Language:
        return self._language.current

    def note_stt_language(self, code: str | None) -> None:
        self._stt_language = code

    def stt_node(
        self, audio: AsyncIterable[rtc.AudioFrame], model_settings: ModelSettings
    ):
        """Observe incoming audio frames into a bounded buffer without altering STT."""
        if self._acoustic_processor is None or self._audio_buffer is None:
            return Agent.default.stt_node(self, audio, model_settings)

        buf = self._audio_buffer

        async def _tap_audio() -> AsyncIterator[rtc.AudioFrame]:
            async for frame in audio:
                try:
                    buf.append(bytes(frame.data), frame.sample_rate, frame.num_channels)
                except Exception:
                    pass
                yield frame

        return Agent.default.stt_node(self, _tap_audio(), model_settings)

    def finalize_turn_audio(
        self, turn_id: str, word_count: int | None = None, language: str = "en"
    ) -> bool:
        """Submit finalized audio and report whether this turn has pending analysis."""
        if self._acoustic_processor is None or self._audio_buffer is None:
            return False
        pcm_bytes, sr, ch = self._audio_buffer.take_bytes()
        if pcm_bytes:
            return self._acoustic_processor.submit(
                turn_id,
                pcm_bytes,
                sr,
                num_channels=ch,
                word_count=word_count,
                language=language,
            )
        return False

    async def load_backend_context(self) -> None:
        """Fetch authorized session context and role-scoped memory from MindCare ASP.NET API."""
        if self._audio_buffer is not None:
            # Never carry stale pre-reconnect audio into a resumed session.
            self._audio_buffer.clear()
        if self._api is None or not self._user_id or not self._session_id:
            return
        ctx = await self._api.get_session_context(
            self._session_id, self._mode, self._user_id, self._child_profile_id
        )
        if ctx is not None:
            self._session_context = ctx
            ctx_conv_id = getattr(ctx, "conversation_id", None)
            if isinstance(ctx_conv_id, str) and ctx_conv_id.strip() and ctx_conv_id.strip().lower() != "default":
                self._conversation_id = ctx_conv_id.strip()
            self._long_term_memories = ctx.memories[: self._settings.mindcare_memory_limit]
            await self._workflow_engine.recover_session(self._session_id)
            if hasattr(self._api, "get_worker_context"):
                try:
                    wctx = await self._api.get_worker_context(
                        self._session_id, self._conversation_id
                    )
                    if isinstance(wctx, dict):
                        self._linked_children = [
                            LinkedChildContext.model_validate(c)
                            for c in (wctx.get("linked_children") or [])
                        ]
                        self._pending_support_requests_count = int(wctx.get("pending_support_requests_count") or 0)
                        raw_cc = wctx.get("conversation_context")
                        if isinstance(raw_cc, dict):
                            self._conversation_context = ConversationContextModel.model_validate(raw_cc)
                            if self._conversation_context.conversation_id and self._conversation_context.conversation_id.lower() != "default":
                                self._conversation_id = self._conversation_context.conversation_id
                            if self._conversation_context.active_child_profile_id:
                                self._child_profile_id = self._conversation_context.active_child_profile_id
                        elif wctx.get("child_profile_id"):
                            self._child_profile_id = int(wctx["child_profile_id"])
                except Exception as exc:
                    logger.debug("worker context load skipped: %s", type(exc).__name__)
            return

        # Fallback: try fetching memories independently if context endpoint returned None
        self._long_term_memories = (
            await self._api.get_memories(
                self._mode, self._user_id, self._child_profile_id, session_id=self._session_id
            )
        )[: self._settings.mindcare_memory_limit]

    async def say_or_fallback(self, text: str) -> None:
        """Speak via TTS, falling back to a text event if voice output fails."""
        try:
            self.session.say(text)
        except Exception as error:
            logger.warning("tts output failed (%s); using text fallback", type(error).__name__)
            if self._on_text_fallback is not None:
                self._on_text_fallback(text)

    async def on_enter(self) -> None:
        await self.load_backend_context()
        has_history = bool(
            (self._session_context and self._session_context.recent_conversation)
            or (self._conversation_context and self._conversation_context.recent_history)
            or (self._conversation_context and self._conversation_context.last_navigated_route)
        )
        if has_history:
            logger.info("resuming existing conversation silently without repeating greeting")
            return
        greet = mindcare_prompts.greeting(self._mode, self._settings)
        if self._mode == "parent_buddy" and self._pending_support_requests_count > 0:
            greet += f" By the way, you have {self._pending_support_requests_count} pending support request(s) from your child waiting for review."
        await self.say_or_fallback(greet)

    async def on_user_turn_completed(
        self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage
    ) -> None:
        previous = self._language.current
        current = self._language.update(new_message.text_content or "", self._stt_language)
        if current.tts_code != previous.tts_code:
            try:
                self.session.tts.update_options(target_language_code=current.tts_code)
            except Exception as error:
                logger.warning("tts language switch failed: %s", type(error).__name__)
        if current != previous:
            logger.info("language changed", extra={"from": previous.value, "to": current.value})

    async def evaluate_capability(self, user_text: str) -> MainAIDecision:
        """Decide whether a user turn requires a workflow, capability, or normal conversation."""
        lang = self._language.preview(user_text, self._stt_language)
        current_emotion_report = (
            evaluate_verbal(user_text, lang.value)
            if self._mode == "child_buddy"
            else None
        )
        session_id = self._session_id or "local-session"
        user_id = self._user_id or "local-user"

        if safety.classify_utterance(user_text) == safety.SafetyTier.IMMEDIATE_DANGER:
            active_wf = self._workflow_engine.get_active_for_session(session_id)
            if active_wf is not None:
                await self._workflow_engine.cancel(active_wf.workflow_id)
            return MainAIDecision(
                requires_capability=True,
                conversational_reply=safety.immediate_danger_response(self._mode, lang),
            )

        if self._mode == "parent_buddy" and _PARENT_ADVICE_RE.search(user_text):
            return MainAIDecision(requires_capability=False)

        if self._worker_runtime is not None:
            role = "Parent" if self._mode == "parent_buddy" else "Child"
            auth_ids = [c.child_profile_id for c in self._linked_children]
            if not auth_ids and self._child_profile_id:
                auth_ids = [self._child_profile_id]
            auth_ctx = AuthenticatedUserContext(
                user_id=user_id,
                user_role=role,
                child_profile_id=self._child_profile_id,
                authorized_child_ids=auth_ids,
                linked_children=list(self._linked_children),
                conversation_context=self._conversation_context,
            )
            conv_id = (
                (self._conversation_context.conversation_id if self._conversation_context else None)
                or self._conversation_id
                or (getattr(self._session_context, "conversation_id", None) if self._session_context else None)
            )
            if isinstance(conv_id, str) and conv_id.strip().lower() == "default":
                conv_id = None
            worker_req = MainAgentRequest(
                request_id=f"voice-{uuid.uuid4().hex[:10]}",
                user_context=auth_ctx,
                conversation_id=conv_id,
                voice_session_id=self._session_id or None,
                input_text=user_text,
                input_source="voice",
            )
            worker_res = await self._worker_runtime.handle_turn(worker_req)
            if worker_res.updated_context is not None:
                self._conversation_context = worker_res.updated_context
                if worker_res.updated_context.conversation_id and worker_res.updated_context.conversation_id.lower() != "default":
                    self._conversation_id = worker_res.updated_context.conversation_id
                if worker_res.updated_context.active_child_profile_id:
                    self._child_profile_id = worker_res.updated_context.active_child_profile_id
                if self._api is not None and self._session_id and hasattr(self._api, "save_worker_context"):
                    try:
                        await self._api.save_worker_context(
                            self._session_id,
                            worker_res.updated_context.model_dump(mode="json"),
                        )
                    except Exception:
                        pass
            if worker_res.handled_by_worker:
                if worker_res.navigation_route:
                    if self._on_navigation_event is not None:
                        meta = worker_res.navigation_metadata
                        self._on_navigation_event(
                            {
                                "route": worker_res.navigation_route,
                                "routeKey": meta.route_key if meta else None,
                                "childProfileId": meta.child_profile_id if meta else self._child_profile_id,
                                "taskId": worker_res.task_id,
                                "conversationId": self._conversation_id,
                                "correlationId": worker_res.correlation_id,
                                "requiresConfirmation": True,
                            }
                        )
                    elif self._on_navigation is not None:
                        self._on_navigation(worker_res.navigation_route)
                if worker_res.requires_approval:
                    if worker_res.approval_request is not None and self._on_approval_request is not None:
                        self._on_approval_request(worker_res.approval_request.model_dump(mode="json"))
                    return MainAIDecision(
                        requires_capability=True,
                        conversational_reply="I've prepared that action. Please tap Confirm on your screen to approve it.",
                    )
                return MainAIDecision(
                    requires_capability=True,
                    conversational_reply=worker_res.final_response,
                )

            # Never silently fall through to legacy voice planner/chat if application request was not handled
            if _is_application_specific_text(user_text, self._conversation_context):
                return MainAIDecision(
                    requires_capability=True,
                    conversational_reply=(
                        "I couldn't retrieve that MindCare data or complete that navigation right now. "
                        "Please try again shortly."
                    ),
                )

        active_wf = self._workflow_engine.get_active_for_session(session_id)
        if active_wf is not None:
            if re.search(r"\b(cancel|stop|quit|nevermind|never mind)\b", user_text, re.IGNORECASE):
                wf_res = await self._workflow_engine.cancel(active_wf.workflow_id)
                return MainAIDecision(requires_capability=True, conversational_reply=wf_res.spoken_summary)
            skip = bool(re.search(r"\b(skip|next|pass)\b", user_text, re.IGNORECASE))
            confirmed = bool(re.search(r"\b(yes|yeah|sure|confirm|go ahead|haan|हाँ)\b", user_text, re.IGNORECASE))
            wf_res = await self._workflow_engine.handle_user_input(
                active_wf.workflow_id, user_text, confirmed=confirmed, skip=skip
            )
            if wf_res.step_result is not None and self._on_capability_result is not None:
                self._on_capability_result(wf_res.step_result)
            return MainAIDecision(requires_capability=True, conversational_reply=wf_res.spoken_summary)

        plan = self._planner.plan(
            user_text=user_text,
            mode=self._mode,
            language=lang,
            session_context=self._session_context,
            memories=self._long_term_memories,
            has_active_workflow=False,
        )
        if plan.selected_type == "workflow" and plan.selected_name in (
            "calm_relax_routine",
            "daily_wellbeing_routine",
            "journal_guided_routine",
        ):
            wf_res = await self._workflow_engine.start_workflow(
                workflow_type=plan.selected_name,
                user_id=user_id,
                mode=self._mode,
                session_id=session_id,
                child_profile_id=self._child_profile_id,
                language=lang,
                user_utterance=user_text,
            )
            if wf_res.step_result is not None and self._on_capability_result is not None:
                self._on_capability_result(wf_res.step_result)
            return MainAIDecision(requires_capability=True, conversational_reply=wf_res.spoken_summary)
        if self._pending_confirmation_id is not None:
            pending_id = self._pending_confirmation_id
            self._pending_confirmation_id = None
            if re.search(r"\b(yes|confirm|go ahead|please send|haan|हाँ)\b", user_text, re.IGNORECASE):
                if hasattr(self._orchestrator, "confirm_and_dispatch"):
                    confirmed_res = await self._orchestrator.confirm_and_dispatch(  # type: ignore[attr-defined]
                        pending_id,
                        self._user_id or "local-user",
                        self._session_id or "local-session",
                    )
                    if self._on_capability_result is not None:
                        self._on_capability_result(confirmed_res)
                    return MainAIDecision(
                        requires_capability=True,
                        conversational_reply=confirmed_res.spoken_summary,
                    )

        req: CapabilityRequest | None = None
        if self._pending_offer in ("breathing.start", "game.start"):
            offered = self._pending_offer
            self._pending_offer = None
            if re.search(r"\b(yes|yeah|sure|ok|okay|please|haan|हाँ)\b", user_text, re.IGNORECASE):
                dur_match = re.search(r"\b(\d{1,2})\s*(?:min|minute|minutes)\b", user_text, re.IGNORECASE)
                dur = max(1, min(15, int(dur_match.group(1)))) if dur_match else 3
                req = CapabilityRequest(
                    session_id=self._session_id or "local-session",
                    mode=self._mode,
                    user_id=self._user_id or "local-user",
                    child_profile_id=self._child_profile_id,
                    capability=offered,
                    parameters={"style": "Gentle", "durationMinutes": dur} if offered == "breathing.start" else {"gameType": "Grounding"},
                    language=lang,
                    rationale=f"Child accepted offered {offered} activity.",
                )

        if req is None:
            req = detect_capability_intent(
                text=user_text,
                mode=self._mode,
                session_id=self._session_id or "local-session",
                user_id=self._user_id or "local-user",
                child_profile_id=self._child_profile_id,
                language=lang,
            )

        if req is None:
            if self._mode == "child_buddy" and re.search(
                r"\b(i feel stressed|i am stressed|feeling stressed|i feel anxious|i am nervous)\b",
                user_text,
                re.IGNORECASE,
            ):
                self._pending_offer = "breathing.start"
                return MainAIDecision(
                    requires_capability=True,
                    conversational_reply="It sounds like a lot is on your mind. Would you like to try a short breathing exercise together?",
                )
            if (
                self._mode == "child_buddy"
                and self._intelligence is not None
                and current_emotion_report is not None
                and not current_emotion_report.explicit_self_report
                and not current_emotion_report.corrected
            ):
                cue = self._intelligence.get_active_emotion_cue()
                suggested = getattr(self._intelligence, "_suggested_activities", [])
                if cue is not None and cue.uncertainty != "high":
                    if cue.possible_state == "nervousness" and "breathing.start" not in suggested:
                        self._pending_offer = "breathing.start"
                        self._intelligence.note_suggested_activity("breathing.start")
                        return MainAIDecision(
                            requires_capability=True,
                            conversational_reply="It sounds like you might be feeling a bit nervous. Would you like to try a short, calm breathing exercise together?",
                        )
                    if cue.possible_state == "frustration" and "game.start" not in suggested:
                        self._pending_offer = "game.start"
                        self._intelligence.note_suggested_activity("game.start")
                        return MainAIDecision(
                            requires_capability=True,
                            conversational_reply="That sounds really frustrating. Would you like to try a quick 5-senses grounding activity to reset?",
                        )
            return MainAIDecision(requires_capability=False)

        result = await self._orchestrator.dispatch(req)
        if self._intelligence is not None:
            self._intelligence.note_suggested_activity(req.capability)
        if result.status == CapabilityStatus.NEEDS_CONFIRMATION:
            self._pending_confirmation_id = req.request_id
        if self._on_capability_result is not None:
            self._on_capability_result(result)
        reply = (
            result.clarification_question
            or result.confirmation_prompt
            or result.spoken_summary
            or None
        )
        if result.status == CapabilityStatus.UNAVAILABLE and not reply:
            reply = None
        return MainAIDecision(
            requires_capability=True,
            capability_request=req,
            conversational_reply=reply,
        )

    async def llm_node(
        self, chat_ctx: llm.ChatContext, tools: list[llm.Tool], model_settings: ModelSettings
    ) -> AsyncIterator[llm.ChatChunk]:
        messages = [item for item in chat_ctx.items if item.type == "message"]
        last_text = (messages[-1].text_content or "") if messages else ""
        lang = self._language.preview(last_text, self._stt_language)

        if safety.is_uncertain_transcript(last_text):
            yield llm.ChatChunk(
                id="uncertain-stt",
                delta=llm.ChoiceDelta(
                    role="assistant",
                    content=safety.uncertain_transcript_response(self._mode, lang),
                ),
            )
            return

        if safety.classify_utterance(last_text) == safety.SafetyTier.IMMEDIATE_DANGER:
            yield llm.ChatChunk(
                id="safety-override",
                delta=llm.ChoiceDelta(
                    role="assistant",
                    content=safety.immediate_danger_response(self._mode, lang),
                ),
            )
            return

        decision = await self.evaluate_capability(last_text)
        if decision.requires_capability and decision.conversational_reply:
            yield llm.ChatChunk(
                id="capability-orchestrator",
                delta=llm.ChoiceDelta(
                    role="assistant",
                    content=safety.validate_output(decision.conversational_reply, self._mode),
                ),
            )
            return

        prepared = await self.prepare_turn(chat_ctx)
        try:
            async for chunk in Agent.default.llm_node(self, prepared, tools, model_settings):
                yield chunk
        except Exception as error:
            logger.warning("gemini llm_node failed (%s); returning safe fallback", type(error).__name__)
            yield llm.ChatChunk(
                id="gemini-fallback",
                delta=llm.ChoiceDelta(
                    role="assistant",
                    content=safety.gemini_fallback_response(self._mode, lang),
                ),
            )

    async def prepare_turn(self, chat_ctx: llm.ChatContext) -> llm.ChatContext:
        messages = [item for item in chat_ctx.items if item.type == "message"]
        if not messages or messages[-1].role != "user":
            return chat_ctx
        question = messages[-1].text_content or ""
        if not question.strip():
            return chat_ctx

        language = self._language.preview(question, self._stt_language)

        passages = None
        if self._retrieve is not None and not is_small_talk(question):
            found = await self._search(self._search_query(question, messages[:-1]))
            if found is not None and self._on_sources:
                self._on_sources(found)
            passages = found or []

        compacted = self._memory.compact(chat_ctx) if self._memory else chat_ctx
        prepared = compacted.copy()
        index = prepared.index_by_id(messages[-1].id)

        backend_context = self._session_context.formatted_context if self._session_context else ""
        if (
            self._mode == "child_buddy"
            and self._session_context
            and self._session_context.emotional_memory_context
        ):
            memory_context = safety.sanitize_untrusted_passage(
                self._session_context.emotional_memory_context, 1200
            )
            backend_context = f"{backend_context}\n\n{memory_context}".strip()
        if self._conversation_context is not None:
            extra_ctx: list[str] = []
            if self._conversation_context.active_child_name:
                extra_ctx.append(f"Active child in conversation: {self._conversation_context.active_child_name}")
            if self._conversation_context.last_report is not None:
                rep = self._conversation_context.last_report
                extra_ctx.append(
                    f"Last retrieved report ({rep.resource_type} for {rep.child_name}): {rep.summary}"
                )
            if extra_ctx:
                backend_context = (f"{backend_context}\n\n" + "\n".join(extra_ctx)).strip()
        if self._session_context and self._session_context.recent_conversation:
            hist_lines = [
                f"{m.get('sender', 'user')}: {safety.sanitize_untrusted_passage(str(m.get('message', '')), 160)}"
                for m in self._session_context.recent_conversation[-6:]
            ]
            if hist_lines:
                backend_context = (
                    f"{backend_context}\n\n[RECENT CONVERSATION HISTORY]\n" + "\n".join(hist_lines)
                ).strip()
        memories = self._long_term_memories

        context = mindcare_prompts.turn_context(
            mode=self._mode,
            language=language,
            passages=passages,
            backend_context=backend_context,
            memories=memories,
            summary=self._memory.summary if self._memory else "",
            guidance=(
                self._intelligence.guidance(current_text=question)
                if self._intelligence
                else ""
            ),
            age=self._session_context.age if self._session_context else None,
        )
        prepared.items[index] = messages[-1].model_copy(
            update={"content": [context, *messages[-1].content, "</untrusted_caller_utterance>"]}
        )
        return prepared

    @staticmethod
    def _search_query(question: str, earlier: list[llm.ChatMessage]) -> str:
        if len(question.split()) > 5:
            return question
        previous = next((m for m in reversed(earlier) if m.role == "user"), None)
        return f"{previous.text_content} {question}" if previous else question

    async def _search(self, query: str) -> Passages | None:
        if self._last_search and self._last_search[0] == query:
            return self._last_search[1]
        passages = await self._retrieve(query)
        if passages is not None:
            self._last_search = (query, passages)
        return passages
