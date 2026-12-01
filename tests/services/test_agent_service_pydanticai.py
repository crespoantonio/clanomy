import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine

from src.services.agent.service import AgentService
from src.services.agent.session_store import HybridAgentSessionStore, slice_atomic_user_turns
from src.services.agent.tools import AgentContext
from src.services.query.models import DecryptedTransaction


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


def test_agent_context_family_id_none_resolves_to_user_id():
    """AC 27.3.1: AgentContext accepts family_id=None and resolves effective_family_id to user_id."""
    uid = uuid4()
    ctx = AgentContext(user_id=uid, family_id=None)
    assert ctx.family_id is None
    assert ctx.effective_family_id == uid

    fid = uuid4()
    ctx_family = AgentContext(user_id=uid, family_id=fid)
    assert ctx_family.effective_family_id == fid


def test_slice_atomic_user_turns_preserves_tool_pairs_and_thought_signatures():
    """AC 27.3.4: Atomic slicing cuts strictly at UserPromptPart boundaries and keeps ThinkingPart signatures."""
    messages: list[ModelMessage] = [
        # Turn 1 (with tool call + thinking signature) -> should be dropped
        ModelRequest(parts=[UserPromptPart(content="Turn 1 question")]),
        ModelResponse(
            parts=[
                ThinkingPart(content="t1", signature="sig_turn_1"),
                ToolCallPart(tool_name="query_savings", args={"currency": "USD"}, tool_call_id="c1"),
            ]
        ),
        ModelRequest(parts=[ToolReturnPart(tool_name="query_savings", content={"balance": 100}, tool_call_id="c1")]),
        ModelResponse(parts=[TextPart(content="Turn 1 answer")]),
        # Turn 2 (with tool call + thinking signature) -> should be kept as oldest of last 3
        ModelRequest(parts=[UserPromptPart(content="Turn 2 question")]),
        ModelResponse(
            parts=[
                ThinkingPart(content="t2", signature="sig_turn_2_keep"),
                ToolCallPart(tool_name="search_ledger", args={"search_terms": ["auto"]}, tool_call_id="c2"),
            ]
        ),
        ModelRequest(parts=[ToolReturnPart(tool_name="search_ledger", content={"total": "500.00"}, tool_call_id="c2")]),
        ModelResponse(parts=[TextPart(content="Turn 2 answer")]),
        # Turn 3
        ModelRequest(parts=[UserPromptPart(content="Turn 3 question")]),
        ModelResponse(parts=[TextPart(content="Turn 3 answer")]),
        # Turn 4
        ModelRequest(parts=[UserPromptPart(content="Turn 4 question")]),
        ModelResponse(parts=[TextPart(content="Turn 4 answer")]),
    ]

    sliced = slice_atomic_user_turns(messages, max_user_turns=3)

    # Starts cleanly on Turn 2's UserPromptPart
    assert isinstance(sliced[0], ModelRequest)
    assert isinstance(sliced[0].parts[0], UserPromptPart)
    assert sliced[0].parts[0].content == "Turn 2 question"

    # Turn 1 is completely absent; Turn 2's ThinkingPart signature & ToolCall/ToolReturn pair are intact
    assert len(sliced) == 8
    assert isinstance(sliced[1], ModelResponse)
    assert isinstance(sliced[1].parts[0], ThinkingPart)
    assert sliced[1].parts[0].signature == "sig_turn_2_keep"
    assert isinstance(sliced[2], ModelRequest)
    assert isinstance(sliced[2].parts[0], ToolReturnPart)
    assert sliced[2].parts[0].tool_call_id == "c2"


@pytest.mark.asyncio
async def test_session_store_model_messages_round_trip_preserves_thought_signature(session_db):
    """AC 27.3.4: HybridAgentSessionStore persists and restores ModelMessage payloads via ModelMessagesTypeAdapter."""
    uid = uuid4()
    store1 = HybridAgentSessionStore(engine=session_db)

    msgs: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="Cuanto pague de auto?")]),
        ModelResponse(
            parts=[
                ThinkingPart(content="reasoning", signature="gemini_sig_xyz"),
                ToolCallPart(tool_name="search_ledger", args={"exact_concepts": ["Plan Rombo"]}, tool_call_id="tc_1"),
            ]
        ),
        ModelRequest(parts=[ToolReturnPart(tool_name="search_ledger", content={"total": "1200.00"}, tool_call_id="tc_1")]),
        ModelResponse(parts=[TextPart(content="Pagaste $1,200.00.")]),
    ]

    await store1.save_model_messages(uid, None, msgs, max_user_turns=3)

    # Cold store reading from SQLite/PostgreSQL
    store2 = HybridAgentSessionStore(engine=session_db)
    restored = await store2.get_model_messages(uid, None, max_user_turns=3)

    assert len(restored) == 4
    assert isinstance(restored[1], ModelResponse)
    assert isinstance(restored[1].parts[0], ThinkingPart)
    assert restored[1].parts[0].signature == "gemini_sig_xyz"
    assert isinstance(restored[2], ModelRequest)
    assert isinstance(restored[2].parts[0], ToolReturnPart)
    assert restored[2].parts[0].tool_call_id == "tc_1"


@pytest.mark.asyncio
async def test_pydanticai_multi_step_model_retry_recovery(session_db):
    """AC 27.3.3 & 27.3.6: FunctionModel recovers from search_ledger ModelRetry using distinct_concepts_in_window."""
    uid = uuid4()
    now = datetime.now(timezone.utc)
    mock_txs = [
        DecryptedTransaction(
            id=uuid4(),
            family_id=uid,
            user_id=uid,
            amount=450.0,
            currency="USD",
            concept="Plan Rombo",
            category="Transport",
            type="expense",
            timestamp=now - timedelta(days=10),
        )
    ]

    mock_qs = MagicMock()
    mock_qs._resolve_date_range = MagicMock(return_value=(now - timedelta(days=90), now))
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=mock_txs)
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    step = {"count": 0}

    def retry_flow(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        step["count"] += 1
        if step["count"] == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="search_ledger",
                        args={"timeframe": "last_90_days", "search_terms": ["cuota auto"]},
                        tool_call_id="call_1",
                    )
                ]
            )
        if step["count"] == 2:
            # Verify ModelRetry delivered distinct_concepts_in_window in retried ToolReturnPart
            last_req = messages[-1]
            assert any(
                (
                    (isinstance(p, ToolReturnPart) and getattr(p, "outcome", None) == "retried")
                    or isinstance(p, RetryPromptPart)
                )
                and "Plan Rombo" in str(p.content)
                for p in last_req.parts
            )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="search_ledger",
                        args={"timeframe": "last_90_days", "exact_concepts": ["Plan Rombo"]},
                        tool_call_id="call_2",
                    )
                ]
            )
        last_req = messages[-1]
        tool_ret = next(p for p in last_req.parts if isinstance(p, ToolReturnPart))
        payload = tool_ret.content if isinstance(tool_ret.content, dict) else json.loads(tool_ret.content)
        total = payload["totals_by_currency"]["USD"]
        return ModelResponse(parts=[TextPart(content=f"Pagaste ${total} USD en Plan Rombo.")])

    store = HybridAgentSessionStore(engine=session_db)
    service = AgentService(
        model=FunctionModel(retry_flow),
        query_service=mock_qs,
        session_store=store,
    )

    result = await service.run(
        text="Cuanto pague de cuotas de auto en los ultimos 90 dias?",
        user_id=uid,
        family_id=None,
        is_spanish=True,
    )

    assert "450.00" in result["response"]
    assert step["count"] == 3
    # Verify solo user_id was used as effective_family_id
    assert mock_qs._fetch_and_decrypt_transactions.call_args[0][0] == uid


@pytest.mark.asyncio
async def test_fallback_model_recovers_from_groq_400_tool_use_failed(session_db):
    """AC 27.3.2 & 27.3.6: Groq ModelHTTPError(400) automatically fails over to backup model."""
    uid = uuid4()

    def failing_groq(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(
            status_code=400,
            model_name="groq:llama-3.3-70b-versatile",
            body={"error": {"code": "tool_use_failed", "message": "Failed to call a function"}},
        )

    def healthy_backup(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content="Tu saldo total es $1,000.00 USD.")])

    fallback = FallbackModel(
        FunctionModel(failing_groq),
        FunctionModel(healthy_backup),
        fallback_on=(ModelAPIError, ModelHTTPError),
    )

    service = AgentService(
        model=fallback,
        session_store=HybridAgentSessionStore(engine=session_db),
    )

    result = await service.run(
        text="Cuanto tengo ahorrado?",
        user_id=uid,
        family_id=None,
        is_spanish=True,
    )

    assert result["response"] == "Tu saldo total es $1,000.00 USD."


@pytest.mark.asyncio
async def test_circuit_breaker_activates_on_unexpected_model_behavior(session_db):
    """AC 27.3.5: UnexpectedModelBehavior trips the Fallback Circuit Breaker with effective_family_id."""
    uid = uuid4()

    def broken_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise UnexpectedModelBehavior("Model exceeded max retries")

    service = AgentService(
        model=FunctionModel(broken_model),
        session_store=HybridAgentSessionStore(engine=session_db),
    )

    with patch("src.services.query.pipeline.DecoupledQueryPipeline.execute", new_callable=AsyncMock) as mock_pipe:
        mock_pipe.return_value = "Fallback verified total: $250.00 USD"
        result = await service.run(
            text="Cuanto gaste este mes?",
            user_id=uid,
            family_id=None,
            is_spanish=True,
        )

        assert mock_pipe.called
        assert mock_pipe.call_args.kwargs["family_id"] == uid
        assert result["response"] == "Fallback verified total: $250.00 USD"


def test_build_fallback_model_returns_none_without_keys_or_ollama(monkeypatch):
    """build_fallback_model() must not fall back to localhost Ollama when unconfigured."""
    import src.services.agent.service as svc_mod

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.setattr(svc_mod.settings, "AI_API_KEY", None, raising=False)
    monkeypatch.setattr(svc_mod.settings, "AI_PROVIDER", "gemini", raising=False)

    assert svc_mod.build_fallback_model() is None


def test_build_fallback_model_orders_providers_and_default_agent_service(monkeypatch, session_db):
    """build_fallback_model() orders by LLM_PROVIDER and wires into default AgentService()."""
    import src.services.agent.service as svc_mod
    from pydantic_ai.models.test import TestModel

    built_calls = []

    def fake_build(prov_name, primary):
        built_calls.append((prov_name, primary))
        return TestModel(custom_output_text=f"from-{prov_name}")

    monkeypatch.setattr(svc_mod, "_build_single_model", fake_build)
    monkeypatch.setattr(svc_mod.settings, "AI_PROVIDER", "groq")
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)

    model = svc_mod.build_fallback_model()
    assert isinstance(model, FallbackModel)
    assert [c[0] for c in built_calls] == ["groq", "gemini", "openai"]

    default_svc = AgentService()
    assert isinstance(default_svc.model, FallbackModel)


@pytest.mark.asyncio
async def test_execute_agent_tool_wrappers_and_tools_used_telemetry(session_db):
    """AC 27.3.3: @clanomy_agent.tool wrappers populate result['tools_used'] with args and output."""
    uid = uuid4()
    now = datetime.now(timezone.utc)
    mock_txs = [
        DecryptedTransaction(
            id=uuid4(),
            family_id=uid,
            user_id=uid,
            amount=1000.0,
            currency="USD",
            concept="Salary",
            category="Income",
            type="income",
            timestamp=now,
        )
    ]

    mock_qs = MagicMock()
    mock_qs._resolve_date_range = MagicMock(return_value=(now - timedelta(days=30), now))
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=mock_txs)
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    step = {"count": 0}

    def tool_caller(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        step["count"] += 1
        if step["count"] == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="query_savings",
                        args={"currency": "USD", "scope": "family"},
                        tool_call_id="call_sav",
                    ),
                    ToolCallPart(
                        tool_name="query_cash_flow",
                        args={"timeframe": "this_month", "scope": "family"},
                        tool_call_id="call_cf",
                    ),
                    ToolCallPart(
                        tool_name="query_bills",
                        args={"timeframe": "this_month", "status": "pending"},
                        tool_call_id="call_bills",
                    ),
                    ToolCallPart(
                        tool_name="query_history",
                        args={"months": 3, "scope": "family"},
                        tool_call_id="call_hist",
                    ),
                ]
            )
        return ModelResponse(parts=[TextPart(content="Tienes $1,000.00 USD.")])

    service = AgentService(
        model=FunctionModel(tool_caller),
        query_service=mock_qs,
        session_store=HybridAgentSessionStore(engine=session_db),
    )

    result = await service.run(text="Resumen completo", user_id=uid, family_id=None)

    assert result["response"] == "Tienes $1,000.00 USD."
    tool_names = [t["name"] for t in result["tools_used"]]
    assert tool_names == ["query_savings", "query_cash_flow", "query_bills", "query_history"]
    assert all(t["output"]["status"] == "success" for t in result["tools_used"])


@pytest.mark.asyncio
async def test_two_turn_agent_service_history_round_trip_and_four_turn_window(session_db):
    """Two-turn AgentService.run() preserves prior 3 turns + current 4th turn via ProcessHistory."""
    uid = uuid4()
    seen_user_prompts: list[list[str]] = []

    def echo_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompts = [
            p.content
            for m in messages
            if isinstance(m, ModelRequest)
            for p in m.parts
            if isinstance(p, UserPromptPart)
        ]
        seen_user_prompts.append(prompts)
        return ModelResponse(parts=[TextPart(content=f"Reply to {prompts[-1]}")])

    store = HybridAgentSessionStore(engine=session_db)
    svc = AgentService(model=FunctionModel(echo_model), session_store=store)

    await svc.run(text="Turn 1", user_id=uid)
    await svc.run(text="Turn 2", user_id=uid)
    await svc.run(text="Turn 3", user_id=uid)
    await svc.run(text="Turn 4", user_id=uid)

    # On Turn 4, ProcessHistory(max_user_turns=4) must keep all 3 prior turns + Turn 4
    assert seen_user_prompts[1] == ["Turn 1", "Turn 2"]
    assert seen_user_prompts[3] == ["Turn 1", "Turn 2", "Turn 3", "Turn 4"]


@pytest.mark.asyncio
async def test_legacy_append_turn_and_mixed_session_coercion(session_db):
    """Legacy append_turn() + save_model_messages() mixed sessions coerce item-by-item."""
    uid = uuid4()
    store = HybridAgentSessionStore(engine=session_db)

    # 1) Pure legacy append_turn -> get_model_messages
    await store.append_turn(uid, None, "Legacy Q", "Legacy A")
    coerced = await store.get_model_messages(uid, None, max_user_turns=3)
    assert len(coerced) == 2
    assert isinstance(coerced[0], ModelRequest)
    assert coerced[0].parts[0].content == "Legacy Q"
    assert isinstance(coerced[1], ModelResponse)
    assert coerced[1].parts[0].content == "Legacy A"

    # 2) Save ModelMessage turns, then append_turn (simulating Circuit Breaker fallback)
    msgs: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="Pydantic Q")]),
        ModelResponse(
            parts=[
                ThinkingPart(content="think", signature="sig_mixed"),
                ToolCallPart(tool_name="query_savings", args={}, tool_call_id="tc_mix"),
            ]
        ),
        ModelRequest(parts=[ToolReturnPart(tool_name="query_savings", content={"ok": True}, tool_call_id="tc_mix")]),
        ModelResponse(parts=[TextPart(content="Pydantic A")]),
    ]
    await store.save_model_messages(uid, None, msgs, max_user_turns=3)
    await store.append_turn(uid, None, "Fallback Q", "Fallback A")

    mixed = await store.get_model_messages(uid, None, max_user_turns=3)
    assert len(mixed) == 6
    assert isinstance(mixed[1], ModelResponse)
    assert isinstance(mixed[1].parts[0], ThinkingPart)
    assert mixed[1].parts[0].signature == "sig_mixed"
    assert mixed[4].parts[0].content == "Fallback Q"
    assert mixed[5].parts[0].content == "Fallback A"


@pytest.mark.asyncio
async def test_cold_db_read_over_six_model_messages_does_not_truncate_mid_turn(session_db):
    """Cold DB read of >6 ModelMessage items must skip _bound_history(max_turns=6)."""
    uid = uuid4()
    store1 = HybridAgentSessionStore(engine=session_db)

    # 2 tool-call turns = 8 ModelMessage items (> max_turns=6)
    msgs: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="Q1")]),
        ModelResponse(parts=[ToolCallPart(tool_name="query_savings", args={}, tool_call_id="c1")]),
        ModelRequest(parts=[ToolReturnPart(tool_name="query_savings", content={"b": 1}, tool_call_id="c1")]),
        ModelResponse(parts=[TextPart(content="A1")]),
        ModelRequest(parts=[UserPromptPart(content="Q2")]),
        ModelResponse(parts=[ToolCallPart(tool_name="query_bills", args={}, tool_call_id="c2")]),
        ModelRequest(parts=[ToolReturnPart(tool_name="query_bills", content={"b": 2}, tool_call_id="c2")]),
        ModelResponse(parts=[TextPart(content="A2")]),
    ]
    await store1.save_model_messages(uid, None, msgs, max_user_turns=3)

    # Cold store reading from DB
    store2 = HybridAgentSessionStore(engine=session_db)
    restored = await store2.get_model_messages(uid, None, max_user_turns=3)
    assert len(restored) == 8
    assert isinstance(restored[0].parts[0], UserPromptPart)
    assert restored[0].parts[0].content == "Q1"
