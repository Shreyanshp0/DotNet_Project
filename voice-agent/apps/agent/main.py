"""Voice agent worker.

Run from the project root:  python -m apps.agent.main dev
"""

import asyncio
import json
import logging
import uuid

from dotenv import load_dotenv
from livekit.agents import (
    AgentServer,
    AgentSession,
    ChatMessage,
    ConversationItemAddedEvent,
    ErrorEvent,
    JobContext,
    JobProcess,
    UserInputTranscribedEvent,
    cli,
)
from livekit.agents.vad import VAD
from livekit.plugins import silero

from apps.agent import mindcare_prompts, prompts, providers
from apps.agent.assistant import SalesAssistant
from apps.agent.emotion.acoustic_analyzer import AsyncAcousticProcessor
from apps.agent.emotion.baseline_manager import AcousticBaselineManager
from apps.agent.emotion.emotion_config import EmotionConfig
from apps.agent.emotion.emotion_engine import EmotionIntelligenceEngine
from apps.agent.emotion.ser_config import SERConfig
from apps.agent.emotion.speech_emotion_provider import get_ser_provider
from apps.agent.intelligence import CallerTurn, LiveIntelligence
from apps.agent.latency import stage_latencies
from apps.agent.memory import ConversationMemory
from apps.agent.mindcare_assistant import MindCareAssistant, validate_agent_mode
from apps.agent.mindcare_client import MindCareApiClient, VoiceSessionMetadata
from apps.agent.mindcare_intelligence import MindCareVoiceIntelligence, VoiceTurn
from apps.agent.orchestrator import CapabilityRegistry, WorkerOrchestrator, build_child_orchestrator
from apps.agent.worker.runtime import WorkerRuntimeService
from apps.agent.retrieval import ApiRetriever
from packages.core.config import DISPATCH_NAME, MINDCARE_DISPATCH_NAME, ROOT, Settings, get_settings
from packages.core.leads.store import LeadStore

load_dotenv(ROOT / ".env")
logger = logging.getLogger("sales-agent")
_ACOUSTIC_BASELINES = AcousticBaselineManager()


def prewarm(proc: JobProcess) -> None:
    # Load the voice activity model once per process, before any call arrives.
    proc.userdata["vad"] = silero.VAD.load()


def lead_id_from(metadata: str) -> str:
    """The lead id the API placed in the dispatch; a new one if there is none."""
    try:
        lead_id = json.loads(metadata)["lead_id"]
        return uuid.UUID(lead_id).hex
    except (ValueError, KeyError, TypeError, AttributeError):
        return uuid.uuid4().hex


def build_session(settings: Settings, vad: VAD) -> AgentSession:
    return AgentSession(
        stt=providers.build_stt(settings),
        llm=providers.build_llm(settings),
        tts=providers.build_tts(settings),
        # Sarvam decides when a turn ends; the local VAD makes interruption fast.
        vad=vad,
        turn_handling={
            "turn_detection": "stt",
            "endpointing": {"min_delay": settings.endpointing_min_delay},
            "interruption": {
                "mode": "vad",
                "min_duration": settings.interruption_min_duration,
            },
        },
    )


server = AgentServer(setup_fnc=prewarm)


async def sales_entrypoint(ctx: JobContext) -> None:
    settings = get_settings()
    session = build_session(settings, ctx.proc.userdata["vad"])
    background: set[asyncio.Task] = set()

    def run_in_background(coro) -> None:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)

    async def send(topic: str, payload: str) -> None:
        try:
            await ctx.room.local_participant.publish_data(payload, topic=topic)
        except Exception:
            logger.debug("could not send %s to the page; the call may have ended", topic)

    def publish(topic: str, payload: dict) -> None:
        run_in_background(send(topic, json.dumps(payload)))

    def show_sources(passages: list[dict]) -> None:
        sources = [{"document": p["document"], "score": round(p["score"], 3),
                    "heading": p["content"].split("\n", 1)[0]} for p in passages]
        publish("sources", {"sources": sources})

    retriever = ApiRetriever(settings.api_url, settings.retrieval_timeout, call_id=ctx.room.name)
    ctx.add_shutdown_callback(retriever.aclose)

    analysis_client = providers.build_analysis_client(settings)
    intelligence = LiveIntelligence(
        providers.build_analyzer(settings, analysis_client),
        LeadStore(settings.leads_db),
        call_id=ctx.room.name,
        lead_id=lead_id_from(ctx.job.metadata),
        min_monthly_budget=settings.min_monthly_budget_inr,
        on_update=lambda snapshot: publish("lead", snapshot),
    )
    memory = ConversationMemory(
        providers.build_summarizer(settings, analysis_client), window=settings.memory_window
    )
    assistant = SalesAssistant(
        settings,
        retrieve=retriever,
        on_sources=show_sources,
        intelligence=intelligence,
        memory=memory,
    )
    last_agent_message = ""

    async def close_intelligence() -> None:
        await memory.aclose()
        await intelligence.close()
        await analysis_client.aio.aclose()

    ctx.add_shutdown_callback(close_intelligence)

    @session.on("user_input_transcribed")
    def on_transcript(event: UserInputTranscribedEvent) -> None:
        if event.is_final:
            assistant.note_stt_language(event.language)

    @session.on("conversation_item_added")
    def on_item(event: ConversationItemAddedEvent) -> None:
        nonlocal last_agent_message
        item = event.item
        if not isinstance(item, ChatMessage):
            return
        if text := item.text_content:
            session_meta.turn_count += 1
            speaker = "caller" if item.role == "user" else "agent"
            run_in_background(
                intelligence.record(item.id, speaker, text, assistant.language.value)
            )
            if item.role == "user":
                intelligence.submit(CallerTurn(item.id, text, last_agent_message))
            else:
                last_agent_message = text
        stages = stage_latencies(item.role, item.metrics)
        if not stages:
            return
        # Timings only: transcripts are not written to the logs.
        logger.info("latency %s %s", item.role, stages)
        payload = {"role": item.role, "language": assistant.language.value, **stages}
        publish("latency", payload)

    @session.on("error")
    def on_error(event: ErrorEvent) -> None:
        logger.error("pipeline error from %s: %s", type(event.source).__name__, event.error)

    async def enforce_call_limit() -> None:
        await asyncio.sleep(settings.max_call_seconds)
        await session.say(prompts.CALL_LIMIT_MESSAGE, allow_interruptions=False)
        await ctx.delete_room()

    # Connect first so the lead panel can receive the earlier facts.
    await ctx.connect()
    await intelligence.start()
    await session.start(agent=assistant, room=ctx.room)
    publish("lead", intelligence.snapshot())
    limit_task = asyncio.create_task(enforce_call_limit())

    async def stop_limit_timer() -> None:
        limit_task.cancel()

    ctx.add_shutdown_callback(stop_limit_timer)


def parse_mindcare_dispatch_metadata(
    metadata: str, settings: Settings
) -> tuple[str, str, str, int | None, str | None]:
    """Parse trusted dispatch metadata including authoritative conversation_id."""
    try:
        data = json.loads(metadata or "{}")
    except (ValueError, TypeError):
        data = {}
    raw_mode = str(data.get("mode", "child_buddy"))
    mode = validate_agent_mode(raw_mode, settings)
    session_id = str(data.get("session_id") or uuid.uuid4().hex)
    user_id = str(data.get("user_id") or "")
    child_id = data.get("child_profile_id")
    child_profile_id = int(child_id) if isinstance(child_id, int) else None
    raw_conv = data.get("conversation_id")
    conversation_id = (
        raw_conv.strip()
        if isinstance(raw_conv, str) and raw_conv.strip() and raw_conv.strip().lower() != "default"
        else None
    )
    return mode, session_id, user_id, child_profile_id, conversation_id


def parse_mindcare_metadata(metadata: str, settings: Settings) -> tuple[str, str, str, int | None]:
    """Parse trusted dispatch metadata placed by the backend (4-tuple compat)."""
    mode, session_id, user_id, child_profile_id, _ = parse_mindcare_dispatch_metadata(metadata, settings)
    return mode, session_id, user_id, child_profile_id


@server.rtc_session(agent_name=MINDCARE_DISPATCH_NAME)
async def mindcare_entrypoint(ctx: JobContext) -> None:
    settings = get_settings()
    mode, session_id, user_id, child_profile_id, conversation_id = parse_mindcare_dispatch_metadata(
        ctx.job.metadata, settings
    )
    session = build_session(settings, ctx.proc.userdata["vad"])
    background: set[asyncio.Task] = set()

    def run_in_background(coro) -> None:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)

    async def send(topic: str, payload: str) -> None:
        try:
            await ctx.room.local_participant.publish_data(payload, topic=topic)
        except Exception:
            logger.debug("could not send %s to the page; the call may have ended", topic)

    def publish(topic: str, payload: dict) -> None:
        run_in_background(send(topic, json.dumps(payload)))

    api_client = MindCareApiClient(
        base_url=settings.mindcare_api_base_url,
        service_token=settings.mindcare_service_token,
        timeout=settings.mindcare_api_timeout,
        retries=settings.mindcare_api_retries,
    )
    analysis_client = providers.build_analysis_client(settings)
    emotion_engine = (
        EmotionIntelligenceEngine(
            analyze=providers.build_emotion_analyzer(settings, analysis_client),
            config=EmotionConfig(ser_min_confidence=settings.ser_min_confidence),
            baseline_manager=_ACOUSTIC_BASELINES,
        )
        if mode == "child_buddy"
        else None
    )
    intelligence = MindCareVoiceIntelligence(
        analyze=providers.build_mindcare_analyzer(settings, analysis_client),
        api_client=api_client,
        session_id=session_id,
        mode=mode,
        user_id=user_id,
        child_profile_id=child_profile_id,
        on_update=lambda snapshot: publish("mindcare_intelligence", snapshot),
        emotion_engine=emotion_engine,
        ser_wait_timeout_s=settings.ser_timeout_seconds + 0.25,
    )
    ser_provider = (
        get_ser_provider(
            SERConfig(
                model_id=settings.ser_model_id,
                revision=settings.ser_model_revision,
                device=settings.ser_device,
                timeout_seconds=settings.ser_timeout_seconds,
                min_audio_duration_ms=settings.ser_min_audio_duration_ms,
                max_audio_duration_ms=settings.ser_max_audio_duration_ms,
                min_confidence=settings.ser_min_confidence,
            )
        )
        if mode == "child_buddy" and settings.ser_enabled
        else None
    )
    acoustic_processor = (
        AsyncAcousticProcessor(
            on_observation=intelligence.record_acoustic_observation,
            ser_provider=ser_provider,
            on_ser_prediction=intelligence.record_ser_prediction,
        )
        if mode == "child_buddy"
        else None
    )
    memory = ConversationMemory(
        providers.build_mindcare_summarizer(settings, analysis_client),
        window=settings.memory_window,
    )
    session_meta = VoiceSessionMetadata(
        session_id=session_id,
        user_id=user_id,
        child_profile_id=child_profile_id,
        mode=mode,  # type: ignore[arg-type]
        room_name=ctx.room.name,
        store_raw_audio=settings.mindcare_store_raw_audio,
        transcript_retention_days=settings.mindcare_transcript_retention_days,
    )
    worker_runtime = WorkerRuntimeService(
        base_url=settings.mindcare_api_base_url,
        service_token=settings.mindcare_service_token,
    )
    assistant = MindCareAssistant(
        settings=settings,
        mode=mode,
        user_id=user_id,
        session_id=session_id,
        child_profile_id=child_profile_id,
        api_client=api_client,
        retrieve=lambda query: api_client.search_knowledge(query, scope="approved_global"),
        intelligence=intelligence,
        memory=memory,
        on_text_fallback=lambda text: publish("text_fallback", {"text": text, "mode": mode}),
        orchestrator=(
            build_child_orchestrator(api_client)
            if mode == "child_buddy"
            else WorkerOrchestrator(registry=CapabilityRegistry())
        ),
        on_capability_result=lambda res: publish("capability_result", res.model_dump(mode="json")),
        acoustic_processor=acoustic_processor,
        worker_runtime=worker_runtime,
        conversation_id=conversation_id,
        on_navigation=lambda route: publish(
            "navigation", {"route": route, "conversationId": conversation_id, "requiresConfirmation": True}
        ),
        on_navigation_event=lambda payload: publish("navigation", payload),
        on_approval_request=lambda req: publish("approval_request", req),
    )
    last_agent_message = ""

    async def close_mindcare() -> None:
        if acoustic_processor is not None:
            await acoustic_processor.close()
        await memory.aclose()
        await intelligence.close(metadata=session_meta)
        await api_client.aclose()
        await analysis_client.aio.aclose()

    ctx.add_shutdown_callback(close_mindcare)

    @session.on("user_input_transcribed")
    def on_transcript(event: UserInputTranscribedEvent) -> None:
        if event.is_final:
            assistant.note_stt_language(event.language)

    @session.on("conversation_item_added")
    def on_item(event: ConversationItemAddedEvent) -> None:
        nonlocal last_agent_message
        item = event.item
        if not isinstance(item, ChatMessage):
            return
        if text := item.text_content:
            session_meta.turn_count += 1
            speaker = "caller" if item.role == "user" else "agent"
            run_in_background(intelligence.record(item.id, speaker, text, assistant.language.value))
            if item.role == "user":
                acoustic_pending = assistant.finalize_turn_audio(
                    item.id,
                    word_count=len(text.split()),
                    language=assistant.language.value,
                )
                intelligence.submit(
                    VoiceTurn(
                        item.id,
                        text,
                        last_agent_message,
                        acoustic_pending,
                        acoustic_pending
                        and acoustic_processor is not None
                        and acoustic_processor.ser_enabled,
                    )
                )
            else:
                last_agent_message = text
        stages = stage_latencies(item.role, item.metrics)
        if stages:
            logger.info("latency %s %s", item.role, stages)
            publish("latency", {"role": item.role, "language": assistant.language.value, **stages})

    @session.on("error")
    def on_error(event: ErrorEvent) -> None:
        logger.error("pipeline error from %s: %s", type(event.source).__name__, event.error)

    async def enforce_call_limit() -> None:
        await asyncio.sleep(settings.mindcare_session_max_seconds)
        await session.say(mindcare_prompts.CALL_LIMIT_MESSAGE, allow_interruptions=False)
        await ctx.delete_room()

    await ctx.connect()
    if acoustic_processor is not None:
        acoustic_processor.start()
    await intelligence.start()
    await session.start(agent=assistant, room=ctx.room)
    limit_task = asyncio.create_task(enforce_call_limit())
    ctx.add_shutdown_callback(lambda: limit_task.cancel())


if __name__ == "__main__":
    get_settings().require(
        "livekit_url",
        "livekit_api_key",
        "livekit_api_secret",
        "sarvam_api_key",
        "gemini_api_key",
    )
    cli.run_app(server)
