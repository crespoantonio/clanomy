import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
import pytest
from pydantic_ai import ModelRetry

from src.services.agent import (
    AgentContext,
    CLANOMY_TOOLS_DECLARATIONS,
    execute_agent_tool,
)
from src.services.query.models import DecryptedScheduledBill, DecryptedTransaction


@pytest.fixture
def agent_context():
    return AgentContext(
        user_id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        user_name="Tony",
        family_name="Smith Family",
        default_currency="ARS",
        timezone_name="America/Argentina/Buenos_Aires",
        is_spanish=True,
    )


def test_search_ledger_registered_in_declarations():
    names = {d["name"] for d in CLANOMY_TOOLS_DECLARATIONS}
    assert "search_ledger" in names


@pytest.mark.anyio
async def test_search_ledger_bilingual_match_and_decimal_precision(agent_context):
    now = datetime(2026, 11, 15, 15, 0, tzinfo=timezone.utc)
    txs = [
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=716946.16,
            currency="ARS",
            concept="Cuota auto",
            category="Rent/Bills",
            type="expense",
            timestamp=datetime(2026, 9, 10, 15, 0, tzinfo=timezone.utc),
        ),
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=716946.16,
            currency="ARS",
            concept="Cuota auto",
            category="Rent/Bills",
            type="expense",
            timestamp=datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc),
        ),
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=716946.16,
            currency="ARS",
            concept="Cuota auto",
            category="Rent/Bills",
            type="expense",
            timestamp=datetime(2026, 11, 10, 15, 0, tzinfo=timezone.utc),
        ),
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=35000.00,
            currency="ARS",
            concept="Cuota gimnasio",
            category="Leisure",
            type="expense",
            timestamp=datetime(2026, 11, 5, 15, 0, tzinfo=timezone.utc),
        ),
    ]

    mock_qs = MagicMock()
    mock_qs._resolve_date_range = MagicMock(
        return_value=(now - timedelta(days=90), now)
    )
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=txs)
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    res = await execute_agent_tool(
        tool_name="search_ledger",
        args={"search_terms": ["cuotas de autos"], "timeframe": "last_90_days", "group_by": "month"},
        context=agent_context,
        query_service=mock_qs,
    )

    assert res["status"] == "success"
    assert res["matched_count"] == 3
    assert res["totals_by_currency"] == {"ARS": "2150838.48"}
    assert len(res["breakdown_by_group"]) == 3
    assert res["breakdown_by_group"][0]["group"] == "2026-09"
    assert res["breakdown_by_group"][0]["totals_by_currency"] == {"ARS": "716946.16"}


@pytest.mark.anyio
async def test_search_ledger_settled_bill_deduplication_and_exchange_salary_exclusion(agent_context):
    now = datetime(2026, 11, 15, 15, 0, tzinfo=timezone.utc)
    paid_tx_id = uuid.uuid4()
    txs = [
        DecryptedTransaction(
            id=paid_tx_id,
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=50000.0,
            currency="ARS",
            concept="Seguro auto",
            category="Rent/Bills",
            type="expense",
            timestamp=now - timedelta(days=10),
        ),
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=2000.0,
            currency="USD",
            concept="Salary",
            category="Salary",
            type="income",
            timestamp=now - timedelta(days=5),
        ),
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=1000.0,
            currency="USD",
            concept="Exchange USD",
            category="Exchange",
            type="expense",
            timestamp=now - timedelta(days=3),
        ),
    ]
    bills = [
        # Settled bill linked to paid_tx_id -> MUST be deduplicated
        DecryptedScheduledBill(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=50000.0,
            currency="ARS",
            concept="Seguro auto",
            category="Rent/Bills",
            due_date=now - timedelta(days=10),
            status="paid",
            paid_transaction_id=paid_tx_id,
            created_at=now - timedelta(days=20),
        ),
        # Unlinked pending future bill -> MUST be included when window spans future
        DecryptedScheduledBill(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=52000.0,
            currency="ARS",
            concept="Seguro auto",
            category="Rent/Bills",
            due_date=now + timedelta(days=10),
            status="pending",
            paid_transaction_id=None,
            created_at=now - timedelta(days=2),
        ),
    ]

    mock_qs = MagicMock()
    mock_qs._resolve_date_range = MagicMock(
        return_value=(now - timedelta(days=30), now + timedelta(days=30))
    )
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=txs)
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=bills)

    # Default expense query excludes Salary & Exchange and deduplicates paid bill
    res = await execute_agent_tool(
        tool_name="search_ledger",
        args={"timeframe": "all_time", "group_by": "none"},
        context=agent_context,
        query_service=mock_qs,
    )
    assert res["status"] == "success"
    assert res["matched_count"] == 2
    assert res["totals_by_currency"] == {"ARS": "102000.00"}

    # Explicit Exchange query includes Exchange leg
    res_fx = await execute_agent_tool(
        tool_name="search_ledger",
        args={"search_terms": ["exchange"], "timeframe": "all_time"},
        context=agent_context,
        query_service=mock_qs,
    )
    assert res_fx["status"] == "success"
    assert res_fx["matched_count"] == 1
    assert res_fx["totals_by_currency"] == {"USD": "1000.00"}


@pytest.mark.anyio
async def test_search_ledger_plan_rombo_two_step_self_correction(agent_context):
    now = datetime(2026, 11, 15, 15, 0, tzinfo=timezone.utc)
    txs = [
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=450000.0,
            currency="ARS",
            concept="Plan Rombo",
            category="Transport",
            type="expense",
            timestamp=now - timedelta(days=15),
        ),
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=12000.0,
            currency="ARS",
            concept="Supermercado Dia",
            category="Food/Drink",
            type="expense",
            timestamp=now - timedelta(days=2),
        ),
    ]

    mock_qs = MagicMock()
    mock_qs._resolve_date_range = MagicMock(return_value=(now - timedelta(days=90), now))
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=txs)
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    # Step 1 (default envelope mode): returns retry_required with distinct_concepts_in_window
    step1 = await execute_agent_tool(
        tool_name="search_ledger",
        args={"search_terms": ["cuota auto"], "timeframe": "last_90_days"},
        context=agent_context,
        query_service=mock_qs,
    )
    assert step1["status"] == "retry_required"
    assert step1["matched_count"] == 0
    vocab_concepts = {item["concept"] for item in step1["distinct_concepts_in_window"]}
    assert "Plan Rombo" in vocab_concepts
    assert "Supermercado Dia" in vocab_concepts

    # Step 1 (PydanticAI raise_on_retry=True): raises ModelRetry with distinct_concepts_in_window
    with pytest.raises(ModelRetry) as exc_info:
        await execute_agent_tool(
            tool_name="search_ledger",
            args={"search_terms": ["cuota auto"], "timeframe": "last_90_days"},
            context=agent_context,
            query_service=mock_qs,
            raise_on_retry=True,
        )
    retry_payload = json.loads(exc_info.value.message)
    assert any(item["concept"] == "Plan Rombo" for item in retry_payload["distinct_concepts_in_window"])

    # Step 2: agent re-calls with exact_concepts=["Plan Rombo"]
    step2 = await execute_agent_tool(
        tool_name="search_ledger",
        args={"exact_concepts": ["Plan Rombo"], "timeframe": "last_90_days"},
        context=agent_context,
        query_service=mock_qs,
    )
    assert step2["status"] == "success"
    assert step2["matched_count"] == 1
    assert step2["totals_by_currency"] == {"ARS": "450000.00"}


@pytest.mark.anyio
async def test_search_ledger_exemplar_cap_and_personal_scope(agent_context):
    now = datetime(2026, 11, 15, 15, 0, tzinfo=timezone.utc)
    other_user = uuid.uuid4()
    txs = [
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=100.0,
            currency="USD",
            concept="Uber",
            category="Transport",
            type="expense",
            timestamp=now - timedelta(days=i),
        )
        for i in range(12)
    ]
    txs.append(
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=other_user,
            amount=50.0,
            currency="USD",
            concept="Uber",
            category="Transport",
            type="expense",
            timestamp=now,
        )
    )

    mock_qs = MagicMock()
    mock_qs._resolve_date_range = MagicMock(return_value=(now - timedelta(days=30), now))
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=txs)
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    res = await execute_agent_tool(
        tool_name="search_ledger",
        args={"search_terms": ["uber"], "scope": "personal", "group_by": "category"},
        context=agent_context,
        query_service=mock_qs,
    )
    assert res["status"] == "success"
    assert res["matched_count"] == 12
    assert res["totals_by_currency"] == {"USD": "1200.00"}
    assert len(res["exemplars"]) == 10
    assert res["exemplars_truncated"] is True
    assert res["breakdown_by_group"][0]["group"] == "Transport"
    assert res["breakdown_by_group"][0]["count"] == 12


@pytest.mark.anyio
async def test_search_ledger_custom_dates_timezone_resolution(agent_context):
    mock_qs = MagicMock()
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=[])
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    res = await execute_agent_tool(
        tool_name="search_ledger",
        args={"start_date": "2026-09-01", "end_date": "2026-09-30"},
        context=agent_context,
        query_service=mock_qs,
    )
    assert res["status"] == "success"
    assert res["matched_count"] == 0
    # America/Argentina/Buenos_Aires is UTC-3 -> 2026-09-01 00:00:00 ART = 2026-09-01T03:00:00+00:00
    assert res["window"]["start_utc"] == "2026-09-01T03:00:00+00:00"


@pytest.mark.anyio
async def test_search_ledger_invalid_dates_return_error(agent_context):
    mock_qs = MagicMock()
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=[])
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    for args in (
        {"start_date": "2026-02-30", "end_date": "2026-03-01"},
        {"start_date": "not-a-date"},
        {"start_date": "2026-10-15", "end_date": "2026-10-01"},
    ):
        res = await execute_agent_tool(
            tool_name="search_ledger",
            args=args,
            context=agent_context,
            query_service=mock_qs,
        )
        assert res["status"] == "error"
        assert res["error"]["code"] == "EXECUTION_FAILURE"


@pytest.mark.anyio
async def test_search_ledger_categories_and_unrecognized_category(agent_context):
    now = datetime(2026, 11, 15, 15, 0, tzinfo=timezone.utc)
    txs = [
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=100.0,
            currency="USD",
            concept="Uber",
            category="Transport",
            type="expense",
            timestamp=now,
        ),
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=50.0,
            currency="USD",
            concept="Misc Fee",
            category="Other",
            type="expense",
            timestamp=now,
        ),
    ]

    mock_qs = MagicMock()
    mock_qs._resolve_date_range = MagicMock(return_value=(now - timedelta(days=30), now))
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=txs)
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    # Alias "taxi" resolves to "Transport"
    res_alias = await execute_agent_tool(
        tool_name="search_ledger",
        args={"categories": ["taxi"]},
        context=agent_context,
        query_service=mock_qs,
    )
    assert res_alias["status"] == "success"
    assert res_alias["matched_count"] == 1
    assert res_alias["totals_by_currency"] == {"USD": "100.00"}

    # Unrecognized category should NOT match "Other"
    res_unknown = await execute_agent_tool(
        tool_name="search_ledger",
        args={"categories": ["NonExistentCat"]},
        context=agent_context,
        query_service=mock_qs,
    )
    assert res_unknown["status"] == "success"
    assert res_unknown["matched_count"] == 0


@pytest.mark.anyio
async def test_search_ledger_tx_type_and_bill_modes(agent_context):
    now = datetime(2026, 11, 15, 15, 0, tzinfo=timezone.utc)
    mock_qs = MagicMock()
    # Historical window (end < now) so include_scheduled_bills="auto" passes "paid"
    mock_qs._resolve_date_range = MagicMock(
        return_value=(now - timedelta(days=60), now - timedelta(days=1))
    )
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=[])
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    # tx_type="income" skips scheduled bills and passes tx_type="income"
    await execute_agent_tool(
        tool_name="search_ledger",
        args={"tx_type": "income"},
        context=agent_context,
        query_service=mock_qs,
    )
    assert mock_qs._fetch_and_decrypt_transactions.call_args.kwargs["tx_type"] == "income"
    mock_qs._fetch_and_decrypt_scheduled_bills.assert_not_called()

    # tx_type="all" passes tx_type=None and include_scheduled_bills="auto" in historical window -> "paid"
    mock_qs._fetch_and_decrypt_transactions.reset_mock()
    mock_qs._fetch_and_decrypt_scheduled_bills.reset_mock()
    await execute_agent_tool(
        tool_name="search_ledger",
        args={"tx_type": "all", "include_scheduled_bills": "auto"},
        context=agent_context,
        query_service=mock_qs,
    )
    assert mock_qs._fetch_and_decrypt_transactions.call_args.kwargs["tx_type"] is None
    assert mock_qs._fetch_and_decrypt_scheduled_bills.call_args.args[3] == "paid"

    # include_scheduled_bills="none" skips scheduled bills
    mock_qs._fetch_and_decrypt_scheduled_bills.reset_mock()
    await execute_agent_tool(
        tool_name="search_ledger",
        args={"include_scheduled_bills": "none"},
        context=agent_context,
        query_service=mock_qs,
    )
    mock_qs._fetch_and_decrypt_scheduled_bills.assert_not_called()

    # include_scheduled_bills="pending_only" and "paid_only"
    for mode, expected_status in (("pending_only", "pending"), ("paid_only", "paid")):
        mock_qs._fetch_and_decrypt_scheduled_bills.reset_mock()
        await execute_agent_tool(
            tool_name="search_ledger",
            args={"include_scheduled_bills": mode},
            context=agent_context,
            query_service=mock_qs,
        )
        assert mock_qs._fetch_and_decrypt_scheduled_bills.call_args.args[3] == expected_status


@pytest.mark.anyio
async def test_search_ledger_exact_exchange_and_blank_exact_concepts(agent_context):
    now = datetime(2026, 11, 15, 15, 0, tzinfo=timezone.utc)
    txs = [
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=1000.0,
            currency="USD",
            concept="Exchange USD",
            category="Exchange",
            type="expense",
            timestamp=now,
        ),
        DecryptedTransaction(
            id=uuid.uuid4(),
            family_id=agent_context.family_id,
            user_id=agent_context.user_id,
            amount=450000.0,
            currency="ARS",
            concept="Plan Rombo",
            category="Transport",
            type="expense",
            timestamp=now,
        ),
    ]

    mock_qs = MagicMock()
    mock_qs._resolve_date_range = MagicMock(return_value=(now - timedelta(days=30), now))
    mock_qs._fetch_and_decrypt_transactions = AsyncMock(return_value=txs)
    mock_qs._fetch_and_decrypt_scheduled_bills = AsyncMock(return_value=[])

    # Step 2 exact_concepts=["Exchange USD"] must NOT strip Exchange rows
    res_exact = await execute_agent_tool(
        tool_name="search_ledger",
        args={"exact_concepts": ["Exchange USD"]},
        context=agent_context,
        query_service=mock_qs,
    )
    assert res_exact["status"] == "success"
    assert res_exact["matched_count"] == 1
    assert res_exact["totals_by_currency"] == {"USD": "1000.00"}

    # Blank exact_concepts=[""] with search_terms must still trigger Stage D retry_required
    res_blank = await execute_agent_tool(
        tool_name="search_ledger",
        args={"search_terms": ["cuota auto"], "exact_concepts": [""]},
        context=agent_context,
        query_service=mock_qs,
    )
    assert res_blank["status"] == "retry_required"
