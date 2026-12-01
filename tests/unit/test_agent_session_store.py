from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from src.db.models import AgentSession
from src.services.agent.service import AgentService
from src.services.agent.session_store import (
    HybridAgentSessionStore,
    get_agent_session_store,
)


@pytest.fixture
def session_db(monkeypatch):
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(test_engine)

    import src.db.session as db_session
    import src.services.agent.session_store as store_mod

    monkeypatch.setattr(db_session, "engine", test_engine)
    monkeypatch.setattr(store_mod, "_agent_session_store", None)
    return test_engine


@pytest.mark.asyncio
async def test_singleton_survives_agent_service_reinstantiation(session_db):
    """Verify AC 27.1.5 & 27.1.6: Session memory persists across AgentService() re-instantiations."""
    captured_histories = []

    async def mock_chat(
        system_prompt,
        user_prompt,
        tool_declarations,
        tool_executor,
        chat_history=None,
        **kwargs,
    ):
        captured_histories.append(chat_history)
        return f"Reply: {user_prompt}", []

    provider1 = MagicMock()
    provider1.complete_chat_with_tools = AsyncMock(side_effect=mock_chat)
    provider2 = MagicMock()
    provider2.complete_chat_with_tools = AsyncMock(side_effect=mock_chat)

    uid = uuid4()
    fid = uuid4()

    agent1 = AgentService(provider=provider1)
    await agent1.run(text="How much did I spend today?", user_id=uid, family_id=fid)

    # Re-instantiate AgentService (simulating AIOrchestrator._run_agentic_query per-message call)
    agent2 = AgentService(provider=provider2)
    assert agent1.session_store is agent2.session_store
    await agent2.run(text="And yesterday?", user_id=uid, family_id=fid)

    assert captured_histories[0] is None
    assert captured_histories[1] is not None
    assert len(captured_histories[1]) == 2
    assert captured_histories[1][0]["parts"][0]["text"] == "How much did I spend today?"


@pytest.mark.asyncio
async def test_db_fallback_when_lru_is_cold(session_db):
    """Verify AC 27.1.5 & 27.1.6: Cold LRU cache falls back to agent_session DB table."""
    uid = uuid4()
    fid = uuid4()

    store1 = HybridAgentSessionStore(engine=session_db)
    await store1.append_turn(uid, fid, "First question", "First answer")

    # Simulate container restart / different worker with empty LRU
    store2 = HybridAgentSessionStore(engine=session_db)
    assert len(store2._sessions) == 0

    history = await store2.get_history(uid, fid)
    assert len(history) == 2
    assert history[0]["parts"][0]["text"] == "First question"
    assert history[1]["parts"][0]["text"] == "First answer"
    # LRU should now be warmed
    assert f"{fid}:{uid}" in store2._sessions


@pytest.mark.asyncio
async def test_ttl_expiration_over_900s_deletes_db_row(session_db):
    """Verify AC 27.1.5 & 27.1.6: Sessions idle >900s expire on read and delete DB row."""
    uid = uuid4()
    key = f"solo:{uid}"
    stale_time = datetime.now(timezone.utc) - timedelta(seconds=905)

    with Session(session_db) as session:
        session.add(
            AgentSession(
                session_key=key,
                family_id=None,
                user_id=uid,
                messages_json=[
                    {"role": "user", "parts": [{"text": "Stale question"}]},
                    {"role": "model", "parts": [{"text": "Stale answer"}]},
                ],
                updated_at=stale_time,
            )
        )
        session.commit()

    # Cold DB read with >900s age should return [] and delete the DB row
    store = HybridAgentSessionStore(ttl_seconds=900, engine=session_db)
    history = await store.get_history(uid, None)
    assert history == []

    with Session(session_db) as session:
        assert session.get(AgentSession, key) is None


@pytest.mark.asyncio
async def test_hot_lru_ttl_expiration_deletes_db_row(session_db):
    """Verify hot LRU expiration (>900s) also deletes the persisted DB row."""
    uid = uuid4()
    fid = uuid4()
    key = f"{fid}:{uid}"

    store = HybridAgentSessionStore(ttl_seconds=900, engine=session_db)
    await store.append_turn(uid, fid, "Old question", "Old answer")

    # Backdate last_activity in LRU to >900s ago
    store._sessions[key]["last_activity"] = datetime.now(timezone.utc) - timedelta(seconds=901)

    history = await store.get_history(uid, fid)
    assert history == []
    assert key not in store._sessions

    with Session(session_db) as session:
        assert session.get(AgentSession, key) is None


@pytest.mark.asyncio
async def test_clear_session_removes_lru_and_db_row(session_db):
    """Verify AC 27.1.6: clear_session() removes both in-memory LRU and DB persistence."""
    uid = uuid4()
    fid = uuid4()
    key = f"{fid}:{uid}"

    store = get_agent_session_store()
    await store.append_turn(uid, fid, "Remember this", "Noted")
    assert key in store._sessions

    await store.clear_session(uid, fid)
    assert key not in store._sessions
    assert await store.get_history(uid, fid) == []

    with Session(session_db) as session:
        assert session.get(AgentSession, key) is None


@pytest.mark.asyncio
async def test_purge_expired_sessions(session_db):
    """Verify AC 27.1.5: purge_expired_sessions(ttl_seconds=900) removes only expired rows."""
    uid_expired = uuid4()
    uid_active = uuid4()
    now = datetime.now(timezone.utc)

    with Session(session_db) as session:
        session.add(
            AgentSession(
                session_key=f"solo:{uid_expired}",
                family_id=None,
                user_id=uid_expired,
                messages_json=[{"role": "user", "parts": [{"text": "Expired"}]}],
                updated_at=now - timedelta(seconds=950),
            )
        )
        session.add(
            AgentSession(
                session_key=f"solo:{uid_active}",
                family_id=None,
                user_id=uid_active,
                messages_json=[{"role": "user", "parts": [{"text": "Active"}]}],
                updated_at=now - timedelta(seconds=120),
            )
        )
        session.commit()

    store = HybridAgentSessionStore(engine=session_db)
    purged = await store.purge_expired_sessions(ttl_seconds=900)
    assert purged == 1

    with Session(session_db) as session:
        remaining = session.exec(select(AgentSession)).all()
        assert len(remaining) == 1
        assert remaining[0].session_key == f"solo:{uid_active}"


@pytest.mark.asyncio
async def test_max_turns_sliding_window_truncation(session_db):
    """Verify max_turns bounds history in both LRU and DB, and max_turns <= 0 yields empty."""
    uid = uuid4()
    fid = uuid4()

    store = HybridAgentSessionStore(max_turns=4, engine=session_db)
    await store.append_turn(uid, fid, "Turn 1", "Reply 1")
    await store.append_turn(uid, fid, "Turn 2", "Reply 2")
    await store.append_turn(uid, fid, "Turn 3", "Reply 3")

    history = await store.get_history(uid, fid)
    assert len(history) == 4
    assert history[0]["parts"][0]["text"] == "Turn 2"
    assert history[-1]["parts"][0]["text"] == "Reply 3"

    # Cold DB read also sees only the truncated 4 messages
    cold_store = HybridAgentSessionStore(max_turns=4, engine=session_db)
    cold_history = await cold_store.get_history(uid, fid)
    assert len(cold_history) == 4
    assert cold_history[0]["parts"][0]["text"] == "Turn 2"

    # max_turns <= 0 guard
    zero_store = HybridAgentSessionStore(max_turns=0, engine=session_db)
    await zero_store.append_turn(uuid4(), None, "Msg", "Resp")
    assert zero_store._bound_history([{"role": "user"}]) == []


@pytest.mark.asyncio
async def test_max_sessions_lru_eviction(session_db):
    """Verify max_sessions evicts oldest entry from LRU and max_sessions <= 0 does not error."""
    u1, u2, u3 = uuid4(), uuid4(), uuid4()

    store = HybridAgentSessionStore(max_sessions=2, engine=session_db)
    await store.append_turn(u1, None, "U1", "R1")
    await store.append_turn(u2, None, "U2", "R2")
    await store.append_turn(u3, None, "U3", "R3")

    assert len(store._sessions) == 2
    assert f"solo:{u1}" not in store._sessions
    assert f"solo:{u2}" in store._sessions
    assert f"solo:{u3}" in store._sessions

    # max_sessions <= 0 guard
    zero_store = HybridAgentSessionStore(max_sessions=0, engine=session_db)
    await zero_store.append_turn(u1, None, "U1", "R1")
    assert len(zero_store._sessions) == 0
