"""HTTP API client for communicating with the authoritative MindCare ASP.NET backend."""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Protocol

import aiohttp
from pydantic import AliasChoices, BaseModel, Field, ValidationError

logger = logging.getLogger("mindcare-voice-agent")

AgentMode = Literal["child_buddy", "parent_buddy"]


class MindCareMemoryItem(BaseModel):
    id: int | None = None
    category: str = Field(default="Interest", max_length=50)
    key: str = Field(default="", max_length=100)
    value: str = Field(default="", max_length=500)
    confidence: str = Field(default="Inferred", max_length=20)
    source_type: str = Field(
        default="",
        max_length=40,
        validation_alias=AliasChoices("source_type", "sourceType"),
    )


class MindCareActivityFeedback(BaseModel):
    recent_completed_titles: list[str] = Field(
        default_factory=list,
        max_length=8,
        validation_alias=AliasChoices("recent_completed_titles", "recentCompletedTitles"),
    )
    recent_skipped_titles: list[str] = Field(
        default_factory=list,
        max_length=8,
        validation_alias=AliasChoices("recent_skipped_titles", "recentSkippedTitles"),
    )
    unhelpful_or_skipped_categories: list[str] = Field(
        default_factory=list,
        max_length=8,
        validation_alias=AliasChoices(
            "unhelpful_or_skipped_categories", "unhelpfulOrSkippedCategories"
        ),
    )


class MindCareSessionContext(BaseModel):
    session_id: str = Field(min_length=1, max_length=120)
    conversation_id: str = Field(default="", max_length=120)
    role: AgentMode
    user_id: str = Field(min_length=1, max_length=120)
    child_profile_id: int | None = None
    child_first_name: str = Field(default="", max_length=60)
    age: int | None = Field(default=None, ge=0, le=25)
    formatted_context: str = Field(default="", max_length=2500)
    emotional_memory_context: str = Field(default="", max_length=1200)
    memories: list[MindCareMemoryItem] = Field(default_factory=list, max_length=12)
    active_activities: list[str] = Field(default_factory=list, max_length=10)
    activity_feedback: MindCareActivityFeedback | None = None
    recent_conversation: list[dict] = Field(default_factory=list, max_length=15)


@dataclass
class VoiceSessionMetadata:
    session_id: str
    user_id: str
    mode: AgentMode
    room_name: str
    child_profile_id: int | None = None
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    ended_at: str | None = None
    turn_count: int = 0
    store_raw_audio: bool = False
    transcript_retention_days: int = 30

    def mark_ended(self) -> None:
        self.ended_at = datetime.now(timezone.utc).isoformat()


class MindCareBackendProtocol(Protocol):
    async def get_session_context(
        self, session_id: str, role: AgentMode, user_id: str, child_profile_id: int | None = None
    ) -> MindCareSessionContext | None: ...
    async def get_conversation_history(
        self, session_id: str, role: AgentMode, user_id: str
    ) -> list[dict]: ...
    async def get_conversation_history(
        self, session_id: str, role: AgentMode, user_id: str
    ) -> list[dict]:
        data = await self._request(
            "GET", f"/api/voice/history/{session_id}?role={role}&userId={user_id}"
        )
        return data if isinstance(data, list) else []

    async def get_memories(
        self, role: AgentMode, user_id: str, child_profile_id: int | None = None
    ) -> list[MindCareMemoryItem]: ...
    async def persist_turn(
        self, session_id: str, role: AgentMode, speaker: str, text: str, language: str
    ) -> bool: ...
    async def close_session(
        self, session_id: str, metadata: VoiceSessionMetadata | None = None
    ) -> bool: ...


class MindCareApiClient:
    """Async service-to-service client for MindCare ASP.NET endpoints."""

    def __init__(
        self,
        base_url: str,
        service_token: str = "",
        timeout: float = 2.5,
        retries: int = 1,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._service_token = service_token
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._retries = max(0, retries)
        self._session = session
        self._owns_session = session is None

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._service_token:
            headers["X-MindCare-Service-Token"] = self._service_token
        return headers

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        return self._session

    async def _request(self, method: str, path: str, json_body: dict | None = None) -> dict | list | None:
        if not self._base_url:
            return None
        url = f"{self._base_url}{path}"
        session = await self._get_session()

        for attempt in range(self._retries + 1):
            try:
                async with session.request(method, url, json=json_body, headers=self._headers()) as resp:
                    if resp.status >= 500 and attempt < self._retries:
                        await asyncio.sleep(0.1 * (attempt + 1))
                        continue
                    if resp.status >= 400:
                        logger.warning("mindcare api %s %s returned %s", method, path, resp.status)
                        return None
                    if resp.status == 204:
                        return {}
                    return await resp.json()
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
                if attempt < self._retries:
                    await asyncio.sleep(0.1 * (attempt + 1))
                    continue
                logger.warning("mindcare api %s %s failed: %s", method, path, type(error).__name__)
                return None
        return None

    @staticmethod
    def _normalize_context_payload(data: dict) -> dict:
        raw_mode = data.get("role") or data.get("voiceMode") or ""
        if raw_mode == "ChildBuddy":
            raw_mode = "child_buddy"
        elif raw_mode == "ParentBuddy":
            raw_mode = "parent_buddy"
        return {
            "session_id": data.get("session_id") or data.get("sessionId") or "",
            "conversation_id": data.get("conversation_id") or data.get("conversationId") or "",
            "role": raw_mode,
            "user_id": data.get("user_id") or data.get("userId") or "",
            "child_profile_id": data.get("child_profile_id") if "child_profile_id" in data else data.get("childProfileId"),
            "child_first_name": data.get("child_first_name") or data.get("childFirstName") or "",
            "age": data.get("age"),
            "formatted_context": data.get("formatted_context") or data.get("formattedContext") or "",
            "emotional_memory_context": data.get("emotional_memory_context") or data.get("emotionalMemoryContext") or "",
            "memories": data.get("memories") or [],
            "active_activities": data.get("active_activities") or data.get("activeActivities") or [],
            "activity_feedback": data.get("activity_feedback") or data.get("activityFeedback"),
            "recent_conversation": data.get("recent_conversation") or data.get("recentConversation") or [],
        }

    async def get_session_context(
        self,
        session_id: str,
        role: AgentMode,
        user_id: str,
        child_profile_id: int | None = None,
    ) -> MindCareSessionContext | None:
        data = await self._request("GET", f"/api/voice/context?sessionId={session_id}")
        if not isinstance(data, dict):
            return None
        try:
            ctx = MindCareSessionContext.model_validate(self._normalize_context_payload(data))
        except ValidationError:
            logger.warning("invalid session context payload from mindcare api")
            return None
        if ctx.role != role or (user_id and ctx.user_id != user_id):
            logger.warning("session context role/user mismatch rejected")
            return None
        return ctx

    async def get_conversation_history(
        self, session_id: str, role: AgentMode, user_id: str, conversation_id: str = "", take: int = 12
    ) -> list[dict]:
        conv = conversation_id or f"voice-{session_id}"
        data = await self._request(
            "GET", f"/api/voice/conversations/{conv}/history?sessionId={session_id}&take={take}"
        )
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            return data["messages"]
        return data if isinstance(data, list) else []

    async def get_memories(
        self, role: AgentMode, user_id: str, child_profile_id: int | None = None, session_id: str = ""
    ) -> list[MindCareMemoryItem]:
        if not session_id:
            return []
        data = await self._request("GET", f"/api/voice/memory?sessionId={session_id}")
        if not isinstance(data, list):
            return []
        items: list[MindCareMemoryItem] = []
        for raw in data[:12]:
            try:
                items.append(MindCareMemoryItem.model_validate(raw))
            except ValidationError:
                continue
        return items

    async def submit_memory_candidate(
        self, session_id: str, category: str, key: str, value: str
    ) -> bool:
        res = await self._request(
            "POST",
            "/api/voice/memory/candidates",
            {
                "sessionId": session_id,
                "category": category,
                "key": key,
                "value": value[:500],
                "confidence": "Inferred",
            },
        )
        return res is not None

    async def persist_emotional_observation(
        self, session_id: str, source_turn_id: str, observation: dict[str, str]
    ) -> bool:
        body = {
            "sessionId": session_id,
            "sourceTurnId": source_turn_id,
            **observation,
        }
        result = await self._request("POST", "/api/voice/emotional-observations", body)
        return isinstance(result, dict) and result.get("persisted") is True

    async def correct_emotional_observation(
        self, session_id: str, source_turn_id: str
    ) -> bool:
        result = await self._request(
            "POST",
            "/api/voice/emotional-observations/correction",
            {"sessionId": session_id, "sourceTurnId": source_turn_id},
        )
        return isinstance(result, dict) and result.get("corrected") is True

    async def search_knowledge(self, query: str, scope: str = "approved_global") -> list[dict]:
        data = await self._request(
            "POST",
            "/mindcare/knowledge/search",
            {"query": query[:1000], "scope": scope},
        )
        if isinstance(data, dict) and isinstance(data.get("passages"), list):
            return data["passages"]
        return []

    async def persist_turn(
        self,
        session_id: str,
        role: AgentMode,
        speaker: str,
        text: str,
        language: str,
        client_message_id: str | None = None,
    ) -> bool:
        sender = "user" if speaker in ("caller", "user", "child", "parent") else "assistant"
        res = await self._request(
            "POST",
            "/api/voice/messages",
            {
                "sessionId": session_id,
                "clientMessageId": client_message_id,
                "sender": sender,
                "message": text[:2000],
                "language": language,
            },
        )
        return res is not None

    async def send_turn_analysis(self, session_id: str, analysis_payload: dict) -> bool:
        signals = analysis_payload.get("conversationalSignals") or []
        intent = analysis_payload.get("intentCategory") or "general_chat"
        event_type = "safety_event" if analysis_payload.get("explicitSupportRequest") else "session_started"
        meta = f"intent={intent};signals={','.join(str(s) for s in signals[:3])}"[:500]
        res = await self._request(
            "POST",
            "/api/voice/events",
            {"sessionId": session_id, "eventType": event_type, "metadata": meta},
        )
        return res is not None

    async def close_session(
        self, session_id: str, metadata: VoiceSessionMetadata | None = None
    ) -> bool:
        payload: dict = {"sessionId": session_id, "status": "Completed"}
        if metadata is not None:
            metadata.mark_ended()
            payload.update(
                {
                    "durationSeconds": metadata.turn_count * 10,
                    "metadata": f"turns={metadata.turn_count};storeRawAudio={metadata.store_raw_audio}",
                }
            )
        res = await self._request("POST", "/api/voice/end-session", payload)
        return res is not None

    async def upsert_memory(
        self, role: AgentMode, user_id: str, category: str, key: str, value: str
    ) -> bool:
        res = await self._request(
            "POST",
            "/api/voice/memories",
            {"role": role, "userId": user_id, "category": category, "key": key, "value": value[:500]},
        )
        return res is not None

    async def delete_memory(self, role: AgentMode, user_id: str, memory_id: int) -> bool:
        res = await self._request(
            "DELETE", f"/api/voice/memories/{memory_id}?role={role}&userId={user_id}"
        )
        return res is not None

    async def execute_capability(
        self,
        capability_id: str,
        parameters: dict,
        session_id: str,
        correlation_id: str,
        confirmed_by_user: bool = False,
        child_profile_id: int | None = None,
    ) -> dict | None:
        """Execute an approved capability via ASP.NET POST /api/capabilities/execute."""
        if not self._base_url:
            return None
        url = f"{self._base_url}/api/capabilities/execute"
        session = await self._get_session()
        payload: dict = {
            "capabilityId": capability_id,
            "parameters": parameters,
            "sessionId": session_id,
            "correlationId": correlation_id,
            "confirmedByUser": confirmed_by_user,
        }
        if child_profile_id is not None:
            payload["childProfileId"] = child_profile_id

        try:
            async with session.post(url, json=payload, headers=self._headers()) as resp:
                data = await resp.json()
                return data if isinstance(data, dict) else None
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            logger.warning("capability execute %s failed: %s", capability_id, type(error).__name__)
            return None

    async def save_workflow_state(
        self,
        workflow_id: str,
        session_id: str,
        workflow_type: str,
        state: str,
        current_step_index: int,
        steps: list[dict],
        correlation_id: str,
        child_profile_id: int | None = None,
    ) -> dict | None:
        import json

        payload: dict = {
            "workflowId": workflow_id,
            "sessionId": session_id,
            "workflowType": workflow_type,
            "state": state,
            "currentStepIndex": current_step_index,
            "stepsJson": json.dumps(steps),
            "correlationId": correlation_id,
        }
        if child_profile_id is not None:
            payload["childProfileId"] = child_profile_id
        res = await self._request("POST", "/api/capabilities/workflows", payload)
        return res if isinstance(res, dict) else None

    async def get_session_workflows(self, session_id: str) -> list[dict]:
        res = await self._request("GET", f"/api/capabilities/workflows/session/{session_id}")
        return res if isinstance(res, list) else []

    async def get_worker_context(
        self, session_id: str, conversation_id: str | None = None
    ) -> dict | None:
        if not session_id:
            return None
        qs = f"?sessionId={session_id}"
        if conversation_id:
            qs += f"&conversationId={conversation_id}"
        res = await self._request("GET", f"/api/worker/buddy/context{qs}")
        return res if isinstance(res, dict) else None

    async def save_worker_context(
        self, session_id: str, context_payload: dict
    ) -> bool:
        if not session_id or not context_payload:
            return False
        res = await self._request(
            "POST", f"/api/worker/buddy/context?sessionId={session_id}", context_payload
        )
        return isinstance(res, dict) and bool(res.get("saved", False))

    async def aclose(self) -> None:
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None


class MockMindCareBackendAdapter:
    """In-memory mock adapter when ASP.NET /api/voice/* endpoints are not yet available."""

    def __init__(self) -> None:
        self.turns: list[dict] = []
        self.closed_sessions: list[VoiceSessionMetadata] = []

    async def get_session_context(
        self, session_id: str, role: AgentMode, user_id: str, child_profile_id: int | None = None
    ) -> MindCareSessionContext:
        return MindCareSessionContext(
            session_id=session_id,
            role=role,
            user_id=user_id,
            child_profile_id=child_profile_id,
            formatted_context=(
                "Child mode mock context."
                if role == "child_buddy"
                else "Parent-safe mock context (no private child journals or chats)."
            ),
        )

    async def get_conversation_history(
        self, session_id: str, role: AgentMode, user_id: str
    ) -> list[dict]:
        return [t for t in self.turns if t["session_id"] == session_id and t["role"] == role]

    async def get_memories(
        self, role: AgentMode, user_id: str, child_profile_id: int | None = None
    ) -> list[MindCareMemoryItem]:
        return []

    async def persist_turn(
        self, session_id: str, role: AgentMode, speaker: str, text: str, language: str
    ) -> bool:
        self.turns.append(
            {
                "session_id": session_id,
                "role": role,
                "speaker": speaker,
                "text": text,
                "language": language,
            }
        )
        return True

    async def close_session(
        self, session_id: str, metadata: VoiceSessionMetadata | None = None
    ) -> bool:
        if metadata is not None:
            metadata.mark_ended()
            self.closed_sessions.append(metadata)
        return True
