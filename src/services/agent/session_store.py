import asyncio
import json
import logging
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from sqlalchemy import Engine, delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.db.models import AgentSession

logger = logging.getLogger("clanomy.agent.session_store")


def slice_atomic_user_turns(
    messages: Sequence[ModelMessage],
    max_user_turns: int = 3,
) -> List[ModelMessage]:
    """
    Slice message history strictly at outer ModelRequest boundaries containing a UserPromptPart.

    Guarantees zero orphaned ToolCallPart / ToolReturnPart pairs and preserves all
    intermediate ModelResponse parts (including Gemini ThinkingPart / thought_signature).
    """
    if max_user_turns <= 0 or not messages:
        return []

    user_turn_indices = [
        idx
        for idx, msg in enumerate(messages)
        if isinstance(msg, ModelRequest)
        and any(isinstance(part, UserPromptPart) for part in msg.parts)
    ]

    if not user_turn_indices:
        return []

    if len(user_turn_indices) <= max_user_turns:
        return list(messages[user_turn_indices[0]:])

    start_idx = user_turn_indices[-max_user_turns]
    return list(messages[start_idx:])


class HybridAgentSessionStore:
    """
    Hybrid in-memory LRU + PostgreSQL-backed session store for multi-turn agent memory.

    - Module-level singleton preserves conversation context across AgentService() instantiations
      and container restarts.
    - Bounded in-memory LRU cache (`max_sessions=1000`, `max_turns=6`) serves hot reads in O(1).
    - Cold reads fall back to the `agent_session` table.
    - Enforces strict 15-minute inactivity TTL (`ttl_seconds=900`), deleting expired rows on read
      and via scheduled purge.
    """

    def __init__(
        self,
        max_sessions: int = 1000,
        max_turns: int = 6,
        ttl_seconds: int = 900,
        engine: Optional[Engine] = None,
    ):
        self._sessions: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._max_sessions = max_sessions
        self._max_turns = max_turns
        self._ttl_seconds = ttl_seconds
        self._engine = engine
        self._lock = asyncio.Lock()

    def _resolve_engine(self) -> Engine:
        if self._engine is not None:
            return self._engine
        import src.db.session as db_session
        return db_session.engine

    @staticmethod
    def _get_key(user_id: UUID, family_id: Optional[UUID]) -> str:
        return f"{family_id or 'solo'}:{user_id}"

    @staticmethod
    def _to_utc(dt: datetime) -> datetime:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    @staticmethod
    def _deserialize_messages(raw: Any) -> List[Dict[str, Any]]:
        if raw is None:
            return []
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                return []
        if isinstance(raw, list):
            return list(raw)
        return []

    def _bound_history(self, history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if self._max_turns <= 0:
            return []
        if len(history) > self._max_turns:
            return list(history[-self._max_turns:])
        return list(history)

    def _put_lru(
        self,
        key: str,
        history: List[Dict[str, Any]],
        last_activity: datetime,
    ) -> None:
        if self._max_sessions <= 0:
            return
        if key not in self._sessions:
            while len(self._sessions) >= self._max_sessions:
                self._sessions.popitem(last=False)
            self._sessions[key] = {
                "history": list(history),
                "last_activity": last_activity,
            }
        else:
            self._sessions.move_to_end(key)
            self._sessions[key]["history"] = list(history)
            self._sessions[key]["last_activity"] = last_activity

    def _db_get_session(self, key: str) -> Tuple[bool, Optional[Tuple[List[Dict[str, Any]], datetime]]]:
        try:
            eng = self._resolve_engine()
            with Session(eng) as session:
                row = session.get(AgentSession, key)
                if row is None:
                    return True, None
                return True, (self._deserialize_messages(row.messages_json), self._to_utc(row.updated_at))
        except Exception as e:
            logger.warning(f"[HybridAgentSessionStore] DB read failed for {key}: {e}")
            return False, None

    def _db_upsert_session(
        self,
        key: str,
        user_id: UUID,
        family_id: Optional[UUID],
        history: List[Dict[str, Any]],
        updated_at: datetime,
    ) -> None:
        try:
            eng = self._resolve_engine()
            with Session(eng) as session:
                row = session.get(AgentSession, key)
                if row is None:
                    row = AgentSession(
                        session_key=key,
                        family_id=family_id,
                        user_id=user_id,
                        messages_json=list(history),
                        updated_at=updated_at,
                    )
                    session.add(row)
                    try:
                        session.commit()
                    except IntegrityError:
                        session.rollback()
                        existing = session.get(AgentSession, key)
                        if existing is not None:
                            existing.family_id = family_id
                            existing.user_id = user_id
                            existing.messages_json = list(history)
                            existing.updated_at = updated_at
                            session.add(existing)
                            session.commit()
                else:
                    row.family_id = family_id
                    row.user_id = user_id
                    row.messages_json = list(history)
                    row.updated_at = updated_at
                    session.add(row)
                    session.commit()
        except Exception as e:
            logger.warning(f"[HybridAgentSessionStore] DB upsert failed for {key}: {e}")

    def _db_delete_session(self, key: str) -> None:
        try:
            eng = self._resolve_engine()
            with Session(eng) as session:
                row = session.get(AgentSession, key)
                if row is not None:
                    session.delete(row)
                    session.commit()
        except Exception as e:
            logger.warning(f"[HybridAgentSessionStore] DB delete failed for {key}: {e}")

    def _db_purge_expired(self, cutoff: datetime) -> int:
        try:
            eng = self._resolve_engine()
            with Session(eng) as session:
                stmt = delete(AgentSession).where(AgentSession.updated_at < cutoff)
                result = session.exec(stmt)
                session.commit()
                return int(result.rowcount or 0)
        except Exception as e:
            logger.warning(f"[HybridAgentSessionStore] DB purge failed: {e}")
            return 0

    async def get_history(self, user_id: UUID, family_id: Optional[UUID]) -> List[Dict[str, Any]]:
        async with self._lock:
            key = self._get_key(user_id, family_id)
            now = datetime.now(timezone.utc)

            if key in self._sessions:
                session_data = self._sessions[key]
                last_active = self._to_utc(session_data["last_activity"])
                if (now - last_active).total_seconds() > self._ttl_seconds:
                    logger.info(
                        f"[HybridAgentSessionStore] Session {key} expired after {self._ttl_seconds}s of inactivity. Flushing stale context."
                    )
                    del self._sessions[key]
                    await asyncio.to_thread(self._db_delete_session, key)
                    return []
                self._sessions.move_to_end(key)
                return list(session_data.get("history", []))

            # Cold LRU cache: fall back to PostgreSQL/SQLite persistence
            ok, db_row = await asyncio.to_thread(self._db_get_session, key)
            if not ok or db_row is None:
                return []

            history, updated_at = db_row
            if (now - updated_at).total_seconds() > self._ttl_seconds:
                logger.info(
                    f"[HybridAgentSessionStore] DB session {key} expired after {self._ttl_seconds}s of inactivity. Deleting stale row."
                )
                await asyncio.to_thread(self._db_delete_session, key)
                return []

            if not any(isinstance(m, dict) and "kind" in m for m in history):
                history = self._bound_history(history)
            self._put_lru(key, history, updated_at)
            return list(history)

    async def append_turn(
        self,
        user_id: UUID,
        family_id: Optional[UUID],
        user_text: str,
        assistant_text: str,
    ) -> None:
        async with self._lock:
            key = self._get_key(user_id, family_id)
            now = datetime.now(timezone.utc)
            history: List[Dict[str, Any]] = []
            skip_db_upsert = False

            if key in self._sessions:
                last_active = self._to_utc(self._sessions[key]["last_activity"])
                if (now - last_active).total_seconds() <= self._ttl_seconds:
                    history = list(self._sessions[key].get("history", []))
            else:
                ok, db_row = await asyncio.to_thread(self._db_get_session, key)
                if not ok:
                    skip_db_upsert = True
                elif db_row is not None:
                    db_hist, updated_at = db_row
                    if (now - updated_at).total_seconds() <= self._ttl_seconds:
                        history = list(db_hist)

            history.append({"role": "user", "parts": [{"text": user_text}]})
            history.append({"role": "model", "parts": [{"text": assistant_text}]})
            if not any(isinstance(m, dict) and "kind" in m for m in history):
                history = self._bound_history(history)

            self._put_lru(key, history, now)
            if not skip_db_upsert:
                await asyncio.to_thread(self._db_upsert_session, key, user_id, family_id, history, now)

    @staticmethod
    def _coerce_model_messages(raw: List[Dict[str, Any]]) -> List[ModelMessage]:
        """Deserialize ModelMessagesTypeAdapter JSON payloads and/or legacy role/parts dicts item-by-item."""
        if not raw:
            return []

        converted: List[ModelMessage] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            if "kind" in item:
                try:
                    converted.extend(ModelMessagesTypeAdapter.validate_python([item]))
                except Exception as e:
                    logger.warning(f"[HybridAgentSessionStore] Skipping invalid ModelMessage item: {e}")
                continue

            # Legacy dict fallback: {"role": "user"|"model", "parts": [{"text": ...}]}
            role = item.get("role")
            parts = item.get("parts") or []
            text = ""
            if parts and isinstance(parts[0], dict):
                text = str(parts[0].get("text") or "")
            if not text:
                continue
            if role == "user":
                converted.append(ModelRequest(parts=[UserPromptPart(content=text)]))
            elif role in ("model", "assistant"):
                converted.append(ModelResponse(parts=[TextPart(content=text)]))
        return converted

    async def get_model_messages(
        self,
        user_id: UUID,
        family_id: Optional[UUID],
        max_user_turns: int = 3,
    ) -> List[ModelMessage]:
        """Return atomic turn-bounded PydanticAI ModelMessage history for the session."""
        raw = await self.get_history(user_id, family_id)
        if not raw:
            return []
        msgs = self._coerce_model_messages(raw)
        return slice_atomic_user_turns(msgs, max_user_turns=max_user_turns)

    async def save_model_messages(
        self,
        user_id: UUID,
        family_id: Optional[UUID],
        messages: Sequence[ModelMessage],
        max_user_turns: int = 3,
    ) -> None:
        """Trim to atomic user turns, serialize via ModelMessagesTypeAdapter, and persist."""
        trimmed = slice_atomic_user_turns(messages, max_user_turns=max_user_turns)
        if not trimmed:
            return
        payload = ModelMessagesTypeAdapter.dump_python(trimmed, mode="json")
        async with self._lock:
            key = self._get_key(user_id, family_id)
            now = datetime.now(timezone.utc)
            self._put_lru(key, payload, now)
            await asyncio.to_thread(self._db_upsert_session, key, user_id, family_id, payload, now)

    async def clear_session(self, user_id: UUID, family_id: Optional[UUID] = None) -> None:
        async with self._lock:
            key = self._get_key(user_id, family_id)
            self._sessions.pop(key, None)
            await asyncio.to_thread(self._db_delete_session, key)

    async def purge_expired_sessions(self, ttl_seconds: Optional[int] = None) -> int:
        async with self._lock:
            effective_ttl = self._ttl_seconds if ttl_seconds is None else ttl_seconds
            now = datetime.now(timezone.utc)
            cutoff = now - timedelta(seconds=effective_ttl)

            expired_keys = [
                k
                for k, v in self._sessions.items()
                if (now - self._to_utc(v["last_activity"])).total_seconds() > effective_ttl
            ]
            for k in expired_keys:
                del self._sessions[k]

            return await asyncio.to_thread(self._db_purge_expired, cutoff)


_agent_session_store: Optional[HybridAgentSessionStore] = None


def get_agent_session_store() -> HybridAgentSessionStore:
    """Returns the module-level singleton HybridAgentSessionStore instance."""
    global _agent_session_store
    if _agent_session_store is None:
        _agent_session_store = HybridAgentSessionStore()
    return _agent_session_store


async def purge_expired_sessions(ttl_seconds: int = 900) -> int:
    """Purges expired agent sessions from both in-memory LRU and the database."""
    return await get_agent_session_store().purge_expired_sessions(ttl_seconds=ttl_seconds)
