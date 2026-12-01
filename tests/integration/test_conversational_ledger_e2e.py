import calendar
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from src.core.config import settings
from src.core.encryption import EncryptionService
from src.db.models import AgentSession, Family, ScheduledBill, Transaction, User
from src.services.ai_orchestrator import AIOrchestrator
from src.services.extraction.fallback import fallback_regex_classify
from src.services.extraction.models import ParsedItem, UnifiedResult


@pytest.fixture
def e2e_ledger_db(monkeypatch):
    """In-memory SQLite database wired into all orchestrator, query, bill, and session services."""
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(test_engine)

    import src.db.session as db_session
    import src.services.agent.session_store as store_mod
    import src.services.ai_orchestrator as orchestrator_mod
    import src.services.family_service as family_mod
    import src.services.handlers.bill_handler as bill_handler_mod
    import src.services.handlers.command_handler as command_handler_mod
    import src.services.handlers.notion_handler as notion_handler_mod
    import src.services.handlers.transaction_handler as tx_handler_mod
    import src.services.query.dataset_router as dataset_router_mod
    import src.services.query.service as query_service_mod

    monkeypatch.setattr(db_session, "engine", test_engine)
    monkeypatch.setattr(orchestrator_mod, "engine", test_engine)
    monkeypatch.setattr(query_service_mod, "engine", test_engine)
    monkeypatch.setattr(dataset_router_mod, "engine", test_engine)
    monkeypatch.setattr(bill_handler_mod, "engine", test_engine)
    monkeypatch.setattr(command_handler_mod, "engine", test_engine)
    monkeypatch.setattr(notion_handler_mod, "engine", test_engine)
    monkeypatch.setattr(tx_handler_mod, "engine", test_engine)
    monkeypatch.setattr(family_mod, "default_engine", test_engine)
    monkeypatch.setattr(store_mod, "_agent_session_store", None)
    monkeypatch.setattr(settings, "ENABLE_AGENTIC_CORE", True)

    from src.services.family_service import FamilyService

    FamilyService._instance = None

    family_id = uuid4()
    user_id = uuid4()

    with Session(test_engine) as session:
        family = Family(
            id=family_id,
            name="Crespo Family",
            plan_type="free",
            default_currency="ARS",
        )
        user = User(
            id=user_id,
            telegram_id=987654321,
            username="tony",
            full_name="Tony Crespo",
            family_id=family_id,
            timezone="America/Argentina/Buenos_Aires",
        )
        session.add(family)
        session.add(user)
        session.commit()

    try:
        yield {
            "engine": test_engine,
            "family_id": family_id,
            "user_id": user_id,
        }
    finally:
        FamilyService._instance = None
        test_engine.dispose()


def _make_fallback_extraction_service():
    svc = MagicMock()
    svc.classify_and_extract = AsyncMock(
        side_effect=lambda text, default_currency=None: fallback_regex_classify(
            text, default_currency=default_currency
        )
    )
    return svc


def _seed_encrypted_transaction(
    engine,
    *,
    family_id: UUID,
    user_id: UUID,
    amount: str,
    currency: str,
    concept: str,
    category: str,
    tx_type: str,
    timestamp: datetime,
) -> UUID:
    enc = EncryptionService()
    tx_id = uuid4()
    with Session(engine) as session:
        tx = Transaction(
            id=tx_id,
            family_id=family_id,
            user_id=user_id,
            amount=enc.encrypt(f"{amount} {currency}"),
            concept=enc.encrypt(concept),
            category=category,
            type=tx_type,
            timestamp=timestamp,
        )
        session.add(tx)
        session.commit()
    return tx_id


def _seed_encrypted_bill(
    engine,
    *,
    family_id: UUID,
    user_id: UUID,
    amount: str,
    currency: str,
    concept: str,
    category: str,
    due_date: datetime,
    status: str = "pending",
    paid_transaction_id: UUID | None = None,
) -> UUID:
    enc = EncryptionService()
    bill_id = uuid4()
    with Session(engine) as session:
        bill = ScheduledBill(
            id=bill_id,
            family_id=family_id,
            user_id=user_id,
            amount=enc.encrypt(f"{amount} {currency}"),
            concept=enc.encrypt(concept),
            category=category,
            due_date=due_date,
            status=status,
            paid_transaction_id=paid_transaction_id,
        )
        session.add(bill)
        session.commit()
    return bill_id


def _extract_tool_payload(message: ModelRequest) -> dict:
    tool_ret = next(p for p in message.parts if isinstance(p, ToolReturnPart))
    return (
        tool_ret.content
        if isinstance(tool_ret.content, dict)
        else json.loads(tool_ret.content)
    )


@pytest.mark.anyio
async def test_ac_27_5_1_exact_production_reproduction_e2e(e2e_ledger_db, monkeypatch):
    """
    AC 27.5.1:
    1. Logging 'Cuota auto $716946,16 10/12' returns a Spanish scheduled bill confirmation.
    2. Asking 'Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?' routes through
       AgentService -> search_ledger and returns exact 3-month 'Cuota auto' subtotal, excluding
       Salary, Exchange, Cuota gimnasio, and future unpaid bills.
    3. Asking follow-up '¿Y cuánto me queda pendiente este mes?' within 15 minutes resolves the
       pending $716,946.16 ARS bill using persisted session context.
    """
    engine = e2e_ledger_db["engine"]
    family_id = e2e_ledger_db["family_id"]
    user_id = e2e_ledger_db["user_id"]
    now = datetime.now(timezone.utc)

    # Seed 3 monthly "Cuota auto" expenses within the last 90 days (3 * 716946.16 = 2150838.48)
    for days_ago in (65, 35, 5):
        _seed_encrypted_transaction(
            engine,
            family_id=family_id,
            user_id=user_id,
            amount="716946.16",
            currency="ARS",
            concept="Cuota auto",
            category="Rent/Bills",
            tx_type="expense",
            timestamp=now - timedelta(days=days_ago),
        )

    # Seed unrelated expense, Salary income, and USD Exchange swap that must be excluded
    _seed_encrypted_transaction(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="35000.00",
        currency="ARS",
        concept="Cuota gimnasio",
        category="Leisure",
        tx_type="expense",
        timestamp=now - timedelta(days=10),
    )
    _seed_encrypted_transaction(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="3500000.00",
        currency="ARS",
        concept="Salary",
        category="Salary",
        tx_type="income",
        timestamp=now - timedelta(days=15),
    )
    _seed_encrypted_transaction(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="200.00",
        currency="USD",
        concept="Currency Exchange (200 USD -> 300000 ARS)",
        category="Exchange",
        tx_type="expense",
        timestamp=now - timedelta(days=8),
    )
    _seed_encrypted_transaction(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="300000.00",
        currency="ARS",
        concept="Currency Exchange (200 USD -> 300000 ARS)",
        category="Exchange",
        tx_type="income",
        timestamp=now - timedelta(days=8),
    )

    # Deterministic FunctionModel exercising real search_ledger & query_bills tools
    captured = {
        "calls": 0,
        "search_payload": None,
        "bills_payload": None,
        "turn2_saw_turn1_history": False,
    }

    def e2e_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        captured["calls"] += 1
        user_prompts = [
            p.content
            for m in messages
            if isinstance(m, ModelRequest)
            for p in m.parts
            if isinstance(p, UserPromptPart)
        ]
        latest_prompt = user_prompts[-1] if user_prompts else ""

        if "cuotas de autos" in latest_prompt.lower():
            last_msg = messages[-1]
            if isinstance(last_msg, ModelRequest) and any(
                isinstance(p, ToolReturnPart) for p in last_msg.parts
            ):
                payload = _extract_tool_payload(last_msg)
                captured["search_payload"] = payload
                ars_total = payload.get("totals_by_currency", {}).get("ARS", "0.00")
                total_dec = Decimal(ars_total)
                return ModelResponse(
                    parts=[
                        TextPart(
                            content=f"Pagaste ${total_dec:,.2f} ARS en cuotas de autos en los últimos 3 meses."
                        )
                    ]
                )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="search_ledger",
                        args={
                            "search_terms": ["cuota auto", "cuotas de autos", "car installment"],
                            "timeframe": "last_90_days",
                            "group_by": "month",
                        },
                        tool_call_id="call_search_auto",
                    )
                ]
            )

        if "pendiente" in latest_prompt.lower():
            captured["turn2_saw_turn1_history"] = any(
                "cuotas de autos" in p.lower() for p in user_prompts[:-1]
            )
            last_msg = messages[-1]
            if isinstance(last_msg, ModelRequest) and any(
                isinstance(p, ToolReturnPart) for p in last_msg.parts
            ):
                payload = _extract_tool_payload(last_msg)
                captured["bills_payload"] = payload
                bills = payload.get("bills", [])
                cuota_bills = [b for b in bills if "cuota auto" in b["concept"].lower()]
                amt = Decimal(str(cuota_bills[0]["amount"])) if cuota_bills else Decimal("0.00")
                return ModelResponse(
                    parts=[
                        TextPart(
                            content=f"Te queda pendiente Cuota auto por ${amt:,.2f} ARS este mes."
                        )
                    ]
                )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="query_bills",
                        args={"timeframe": "this_month", "status": "pending"},
                        tool_call_id="call_query_bills",
                    )
                ]
            )

        return ModelResponse(parts=[TextPart(content="Consulta procesada.")])

    monkeypatch.setattr(
        "src.services.agent.service.build_fallback_model",
        lambda: FunctionModel(e2e_model),
    )

    orchestrator = AIOrchestrator()

    # Step 1: Log scheduled bill "Cuota auto $716946,16 10/12"
    # Compute due date in household timezone so query_bills(timeframe="this_month") resolves it reliably.
    local_now = datetime.now(ZoneInfo("America/Argentina/Buenos_Aires"))
    _, last_day = calendar.monthrange(local_now.year, local_now.month)
    due_in_current_month = local_now.replace(day=min(local_now.day + 1, last_day))
    mock_bill_extractor = MagicMock()
    mock_bill_extractor.classify_and_extract = AsyncMock(
        return_value=UnifiedResult(
            action="log_transaction",
            items=[
                ParsedItem(
                    type="expense",
                    amount=716946.16,
                    category="Rent/Bills",
                    concept="Cuota auto",
                    currency="ARS",
                    is_scheduled_bill=True,
                    due_date=due_in_current_month.strftime("%Y-%m-%d"),
                )
            ],
        )
    )

    res_log = await orchestrator.simulate_message(
        text="Cuota auto $716946,16 10/12",
        default_currency="ARS",
        dry_run=False,
        user_id=str(user_id),
        family_id=str(family_id),
        extraction_service=mock_bill_extractor,
    )
    assert res_log["status"] == "success"
    assert "Factura(s) Programada(s)" in res_log["bot_response"]
    assert "Total pendiente por pagar" in res_log["bot_response"]
    assert "Cuota auto" in res_log["bot_response"]
    assert "Total Pending" not in res_log["bot_response"]

    with Session(engine) as session:
        persisted_bills = session.exec(
            select(ScheduledBill).where(ScheduledBill.family_id == family_id)
        ).all()
        assert len(persisted_bills) == 1
        assert persisted_bills[0].status == "pending"

    # Step 2: Query 3-month "Cuota auto" payments via deterministic fallback_regex_classify
    fallback_extractor = _make_fallback_extraction_service()
    res_query = await orchestrator.simulate_message(
        text="Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?",
        default_currency="ARS",
        dry_run=False,
        user_id=str(user_id),
        family_id=str(family_id),
        extraction_service=fallback_extractor,
    )
    assert res_query["status"] == "success"
    assert captured["search_payload"] is not None
    assert captured["search_payload"]["matched_count"] == 3
    assert captured["search_payload"]["totals_by_currency"] == {"ARS": "2150838.48"}
    assert len(captured["search_payload"]["breakdown_by_group"]) >= 1
    assert "2,150,838.48" in res_query["bot_response"]
    assert "35,000" not in res_query["bot_response"]
    assert "3,500,000" not in res_query["bot_response"]

    # Step 3: Follow-up within 15 minutes resolves pending $716,946.16 ARS bill using session context
    res_followup = await orchestrator.simulate_message(
        text="¿Y cuánto me queda pendiente este mes?",
        default_currency="ARS",
        dry_run=False,
        user_id=str(user_id),
        family_id=str(family_id),
        extraction_service=fallback_extractor,
    )
    assert res_followup["status"] == "success"
    assert captured["turn2_saw_turn1_history"] is True
    assert captured["bills_payload"] is not None
    cuota_bills = [
        b
        for b in captured["bills_payload"].get("bills", [])
        if "cuota auto" in b["concept"].lower()
    ]
    assert len(cuota_bills) == 1
    assert "716,946.16" in res_followup["bot_response"]


@pytest.mark.anyio
async def test_ac_27_5_2_two_step_alias_self_correction_and_settled_bill_deduplication_e2e(
    e2e_ledger_db, monkeypatch
):
    """
    AC 27.5.2:
    Querying 'car installments last 3 months' against encrypted 'Plan Rombo' rows triggers
    ModelRetry -> exact_concepts=['Plan Rombo'] -> exact Decimal total, and a paid ScheduledBill
    linked via paid_transaction_id is counted once.
    """
    engine = e2e_ledger_db["engine"]
    family_id = e2e_ledger_db["family_id"]
    user_id = e2e_ledger_db["user_id"]
    now = datetime.now(timezone.utc)

    # Seed 3 "Plan Rombo" transactions (3 * 450,000.00 = 1,350,000.00 ARS)
    _seed_encrypted_transaction(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="450000.00",
        currency="ARS",
        concept="Plan Rombo",
        category="Transport",
        tx_type="expense",
        timestamp=now - timedelta(days=70),
    )
    _seed_encrypted_transaction(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="450000.00",
        currency="ARS",
        concept="Plan Rombo",
        category="Transport",
        tx_type="expense",
        timestamp=now - timedelta(days=40),
    )
    settled_tx_id = _seed_encrypted_transaction(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="450000.00",
        currency="ARS",
        concept="Plan Rombo",
        category="Transport",
        tx_type="expense",
        timestamp=now - timedelta(days=10),
    )
    # Paid ScheduledBill linked to settled_tx_id -> must be deduplicated (counted once)
    _seed_encrypted_bill(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="450000.00",
        currency="ARS",
        concept="Plan Rombo",
        category="Transport",
        due_date=now - timedelta(days=10),
        status="paid",
        paid_transaction_id=settled_tx_id,
    )
    # Unrelated transaction
    _seed_encrypted_transaction(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="35000.00",
        currency="ARS",
        concept="Cuota gimnasio",
        category="Leisure",
        tx_type="expense",
        timestamp=now - timedelta(days=5),
    )

    captured = {
        "count": 0,
        "retry_saw_plan_rombo": False,
        "final_payload": None,
    }

    def alias_retry_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        captured["count"] += 1
        if captured["count"] == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="search_ledger",
                        args={
                            "search_terms": ["car installments"],
                            "timeframe": "last_90_days",
                        },
                        tool_call_id="call_alias_1",
                    )
                ]
            )
        if captured["count"] == 2:
            last_req = messages[-1]
            captured["retry_saw_plan_rombo"] = any(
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
                        args={
                            "exact_concepts": ["Plan Rombo"],
                            "timeframe": "last_90_days",
                        },
                        tool_call_id="call_alias_2",
                    )
                ]
            )
        payload = _extract_tool_payload(messages[-1])
        captured["final_payload"] = payload
        ars_total = payload.get("totals_by_currency", {}).get("ARS", "0.00")
        total_dec = Decimal(ars_total)
        return ModelResponse(
            parts=[
                TextPart(
                    content=f"You paid ${total_dec:,.2f} ARS for Plan Rombo over the last 3 months."
                )
            ]
        )

    monkeypatch.setattr(
        "src.services.agent.service.build_fallback_model",
        lambda: FunctionModel(alias_retry_model),
    )

    mock_query_extractor = MagicMock()
    mock_query_extractor.classify_and_extract = AsyncMock(
        return_value=UnifiedResult(action="query", concept="car installments")
    )

    orchestrator = AIOrchestrator()
    res = await orchestrator.simulate_message(
        text="car installments last 3 months",
        default_currency="ARS",
        dry_run=False,
        user_id=str(user_id),
        family_id=str(family_id),
        extraction_service=mock_query_extractor,
    )

    assert res["status"] == "success"
    assert captured["count"] == 3
    assert captured["retry_saw_plan_rombo"] is True
    assert captured["final_payload"] is not None
    assert captured["final_payload"]["matched_count"] == 3
    assert captured["final_payload"]["totals_by_currency"] == {"ARS": "1350000.00"}
    assert "1,350,000.00" in res["bot_response"]


@pytest.mark.anyio
async def test_ac_27_5_3_cross_instance_persistence_and_15min_ttl_decay(
    e2e_ledger_db, monkeypatch
):
    """
    AC 27.5.3:
    Re-instantiating AIOrchestrator() / AgentService() preserves multi-turn context via
    HybridAgentSessionStore (agent_session table) when <900s elapsed, and flushes stale
    history when >900s elapsed.
    """
    import src.services.agent.session_store as store_mod

    engine = e2e_ledger_db["engine"]
    family_id = e2e_ledger_db["family_id"]
    user_id = e2e_ledger_db["user_id"]
    now = datetime.now(timezone.utc)

    _seed_encrypted_transaction(
        engine,
        family_id=family_id,
        user_id=user_id,
        amount="716946.16",
        currency="ARS",
        concept="Cuota auto",
        category="Rent/Bills",
        tx_type="expense",
        timestamp=now - timedelta(days=5),
    )

    observed_prior_prompts: list[list[str]] = []

    def session_probe_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompts = [
            p.content
            for m in messages
            if isinstance(m, ModelRequest)
            for p in m.parts
            if isinstance(p, UserPromptPart)
        ]
        observed_prior_prompts.append(prompts[:-1])
        return ModelResponse(parts=[TextPart(content=f"Respuesta para: {prompts[-1]}")])

    monkeypatch.setattr(
        "src.services.agent.service.build_fallback_model",
        lambda: FunctionModel(session_probe_model),
    )

    fallback_extractor = _make_fallback_extraction_service()

    # Turn 1 on Orchestrator instance 1
    orch1 = AIOrchestrator()
    res1 = await orch1.simulate_message(
        text="Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?",
        default_currency="ARS",
        dry_run=False,
        user_id=str(user_id),
        family_id=str(family_id),
        extraction_service=fallback_extractor,
    )
    assert res1["status"] == "success"
    assert observed_prior_prompts[0] == []

    # Simulate process restart / cold LRU cache (<900s elapsed) and re-instantiate AIOrchestrator
    monkeypatch.setattr(store_mod, "_agent_session_store", None)
    orch2 = AIOrchestrator()
    res2 = await orch2.simulate_message(
        text="¿Y cuánto me queda pendiente este mes?",
        default_currency="ARS",
        dry_run=False,
        user_id=str(user_id),
        family_id=str(family_id),
        extraction_service=fallback_extractor,
    )
    assert res2["status"] == "success"
    assert len(observed_prior_prompts[1]) == 1
    assert "cuotas de autos" in observed_prior_prompts[1][0].lower()

    # Simulate >900s inactivity in agent_session table + cold LRU cache
    with Session(engine) as session:
        row = session.exec(
            select(AgentSession).where(AgentSession.user_id == user_id)
        ).first()
        assert row is not None
        row.updated_at = datetime.now(timezone.utc) - timedelta(seconds=905)
        session.add(row)
        session.commit()

    monkeypatch.setattr(store_mod, "_agent_session_store", None)
    orch3 = AIOrchestrator()
    res3 = await orch3.simulate_message(
        text="¿Cuánto gasté este mes?",
        default_currency="ARS",
        dry_run=False,
        user_id=str(user_id),
        family_id=str(family_id),
        extraction_service=fallback_extractor,
    )
    assert res3["status"] == "success"
    assert observed_prior_prompts[2] == []
