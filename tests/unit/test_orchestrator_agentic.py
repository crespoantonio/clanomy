import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from uuid import uuid4
from sqlmodel import Session, SQLModel, create_engine
from sqlalchemy.pool import StaticPool

from src.core.config import settings
from src.core.encryption import EncryptionService
from src.db.models import User, Family
from src.services.extraction.models import UnifiedResult
from src.services.ai_orchestrator import AIOrchestrator


@pytest.fixture
def agentic_orchestrator_db(monkeypatch):
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool
    )
    SQLModel.metadata.create_all(test_engine)

    monkeypatch.setattr("src.db.session.engine", test_engine)
    monkeypatch.setattr("src.services.ai_orchestrator.engine", test_engine)

    family_id = uuid4()
    user_id = uuid4()

    with Session(test_engine) as session:
        family = Family(id=family_id, name="Tony Family", plan_type="free", default_currency="USD")
        user = User(id=user_id, telegram_id=12345678, username="tony", full_name="Tony Crespo", family_id=family_id)
        session.add(family)
        session.add(user)
        session.commit()

    return {"family_id": family_id, "user_id": user_id, "engine": test_engine}


@pytest.mark.anyio
async def test_orchestrator_routes_query_to_agent_service(agentic_orchestrator_db, monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_AGENTIC_CORE", True)

    user_id = str(agentic_orchestrator_db["user_id"])
    query_text = "cuantos USD tengo en este momento en total?"

    mock_unified = UnifiedResult(
        action="query",
        concept="balance query"
    )

    mock_agent_response = {
        "response": "En este momento tienes un total acumulado de $1,250.00 USD en ahorros familiares 💰.",
        "tools_used": [{"tool": "query_savings", "args": {"currency": "USD"}}]
    }

    with patch("src.services.ai_orchestrator.ExtractionService") as mock_extract_cls, \
         patch("src.services.agent.service.AgentService.run", new_callable=AsyncMock) as mock_agent_run, \
         patch("src.services.query.pipeline.DecoupledQueryPipeline.execute", side_effect=RuntimeError("Pipeline bypassed for fallback test")), \
         patch("src.services.ai_orchestrator.TelegramService") as mock_tg_cls:

        mock_ext_instance = MagicMock()
        mock_ext_instance.classify_and_extract = AsyncMock(return_value=mock_unified)
        mock_extract_cls.return_value = mock_ext_instance

        mock_agent_run.return_value = mock_agent_response

        mock_tg_instance = MagicMock()
        mock_tg_instance.send_message = AsyncMock()
        mock_tg_cls.return_value = mock_tg_instance

        orchestrator = AIOrchestrator()
        result = await orchestrator._orchestrate_impl(
            user_id=user_id,
            text=query_text,
            audio_file_id=None,
            chat_id=12345678,
            message_id=None,
            send_telegram=True,
            dry_run=False
        )

        assert result["status"] == "success"
        assert result["bot_response"] == mock_agent_response["response"]
        mock_agent_run.assert_awaited_once()


@pytest.mark.anyio
async def test_orchestrator_falls_back_when_agentic_core_disabled(agentic_orchestrator_db, monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_AGENTIC_CORE", False)

    user_id = str(agentic_orchestrator_db["user_id"])
    query_text = "cuanto gaste hoy?"

    mock_unified = UnifiedResult(
        action="query",
        concept="spending query"
    )

    with patch("src.services.ai_orchestrator.ExtractionService") as mock_extract_cls, \
         patch("src.services.agent.service.AgentService.run", new_callable=AsyncMock) as mock_agent_run, \
         patch("src.services.query.pipeline.DecoupledQueryPipeline.execute", side_effect=RuntimeError("Pipeline bypassed for fallback test")), \
         patch("src.services.ai_orchestrator.QueryService.parse_intent", new_callable=AsyncMock) as mock_parse_intent, \
         patch.object(AIOrchestrator, "_execute_parsed_query", new_callable=AsyncMock) as mock_exec_query:

        mock_ext_instance = MagicMock()
        mock_ext_instance.classify_and_extract = AsyncMock(return_value=mock_unified)
        mock_extract_cls.return_value = mock_ext_instance

        mock_exec_query.return_value = "Gastos de hoy: $500 ARS"

        orchestrator = AIOrchestrator()
        result = await orchestrator._orchestrate_impl(
            user_id=user_id,
            text=query_text,
            audio_file_id=None,
            chat_id=12345678,
            message_id=None,
            send_telegram=False,
            dry_run=False
        )

        assert result["bot_response"] == "Gastos de hoy: $500 ARS"
        mock_agent_run.assert_not_called()
        mock_parse_intent.assert_awaited_once()


@pytest.mark.anyio
async def test_orchestrator_falls_back_on_agent_service_exception(agentic_orchestrator_db, monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_AGENTIC_CORE", True)

    user_id = str(agentic_orchestrator_db["user_id"])
    query_text = "balance de este mes"

    mock_unified = UnifiedResult(
        action="query",
        concept="month balance"
    )

    with patch("src.services.ai_orchestrator.ExtractionService") as mock_extract_cls, \
         patch("src.services.agent.service.AgentService.run", side_effect=RuntimeError("Gemini timeout")), \
         patch("src.services.query.pipeline.DecoupledQueryPipeline.execute", side_effect=RuntimeError("Pipeline bypassed for fallback test")), \
         patch("src.services.ai_orchestrator.QueryService.parse_intent", new_callable=AsyncMock) as mock_parse_intent, \
         patch.object(AIOrchestrator, "_execute_parsed_query", new_callable=AsyncMock) as mock_exec_query:

        mock_ext_instance = MagicMock()
        mock_ext_instance.classify_and_extract = AsyncMock(return_value=mock_unified)
        mock_extract_cls.return_value = mock_ext_instance

        mock_exec_query.return_value = "Resumen de balance mensual legado"

        orchestrator = AIOrchestrator()
        result = await orchestrator._orchestrate_impl(
            user_id=user_id,
            text=query_text,
            audio_file_id=None,
            chat_id=12345678,
            message_id=None,
            send_telegram=False,
            dry_run=False
        )

        assert result["bot_response"] == "Resumen de balance mensual legado"
        mock_parse_intent.assert_awaited_once()


@pytest.mark.anyio
async def test_orchestrator_calls_agent_service_first_without_pipeline(agentic_orchestrator_db, monkeypatch):
    """AC 27.4.1 & 27.4.5: AgentService is invoked first; DecoupledQueryPipeline is not called when AgentService succeeds."""
    monkeypatch.setattr(settings, "ENABLE_AGENTIC_CORE", True)

    user_id = str(agentic_orchestrator_db["user_id"])
    query_text = "Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"

    mock_unified = UnifiedResult(action="query", concept="cuotas de autos")
    mock_agent_response = {
        "response": "Pagaste $716,946.16 ARS en cuotas de auto en los últimos 3 meses.",
        "tools_used": [{"name": "search_ledger", "args": {"search_terms": ["cuota auto"]}}],
    }

    with patch("src.services.ai_orchestrator.ExtractionService") as mock_extract_cls, \
         patch("src.services.agent.service.AgentService.run", new_callable=AsyncMock) as mock_agent_run, \
         patch("src.services.query.pipeline.DecoupledQueryPipeline.execute", new_callable=AsyncMock) as mock_pipeline_exec:

        mock_ext_instance = MagicMock()
        mock_ext_instance.classify_and_extract = AsyncMock(return_value=mock_unified)
        mock_extract_cls.return_value = mock_ext_instance
        mock_agent_run.return_value = mock_agent_response

        orchestrator = AIOrchestrator()
        result = await orchestrator._orchestrate_impl(
            user_id=user_id,
            text=query_text,
            audio_file_id=None,
            chat_id=12345678,
            message_id=None,
            send_telegram=False,
            dry_run=False,
        )

        assert result["status"] == "success"
        assert result["bot_response"] == mock_agent_response["response"]
        mock_agent_run.assert_awaited_once()
        mock_pipeline_exec.assert_not_called()
        call_kwargs = mock_agent_run.call_args.kwargs
        assert call_kwargs["is_spanish"] is True
        assert call_kwargs["timezone_name"] is not None
        assert call_kwargs["user_name"] == "Tony Crespo"


@pytest.mark.anyio
async def test_orchestrator_zero_amount_inquiry_routes_to_agent_first(agentic_orchestrator_db, monkeypatch):
    """AC 27.4.1: Zero-amount non-payment inquiries route to AgentService first."""
    monkeypatch.setattr(settings, "ENABLE_AGENTIC_CORE", True)

    user_id = str(agentic_orchestrator_db["user_id"])
    query_text = "como venimos este mes?"

    # Simulate extraction returning log_transaction with amount=None
    mock_unified = UnifiedResult(action="log_transaction", amount=None, concept="status")
    mock_agent_response = {
        "response": "Este mes llevas gastado $10,000 ARS.",
        "tools_used": [],
    }

    with patch("src.services.ai_orchestrator.ExtractionService") as mock_extract_cls, \
         patch("src.services.agent.service.AgentService.run", new_callable=AsyncMock) as mock_agent_run, \
         patch("src.services.query.pipeline.DecoupledQueryPipeline.execute", new_callable=AsyncMock) as mock_pipeline_exec, \
         patch.object(AIOrchestrator, "_get_overdue_bills_reminder", return_value="⏰ Recordatorio de Vencimientos: Luz"):

        mock_ext_instance = MagicMock()
        mock_ext_instance.classify_and_extract = AsyncMock(return_value=mock_unified)
        mock_extract_cls.return_value = mock_ext_instance
        mock_agent_run.return_value = mock_agent_response

        orchestrator = AIOrchestrator()
        result = await orchestrator._orchestrate_impl(
            user_id=user_id,
            text=query_text,
            audio_file_id=None,
            chat_id=12345678,
            message_id=None,
            send_telegram=False,
            dry_run=False,
        )

        assert result["status"] == "success"
        assert "Este mes llevas gastado $10,000 ARS." in result["bot_response"]
        assert "Recordatorio de Vencimientos" in result["bot_response"]
        mock_agent_run.assert_awaited_once()
        mock_pipeline_exec.assert_not_called()


def test_spanish_hardening_cuota_auto_and_fallback_query():
    """AC 27.4.2, 27.4.3 & 27.4.5: Spanish detection, scheduled bill rendering, preflight query detection, and regex fallback."""
    from src.templates.common import is_spanish_text
    from src.templates.bills import format_batch_bills_header
    from src.services.extraction.fallback import fallback_regex_classify
    from src.api.routes.telegram import _is_query_or_command

    bill_text = "Cuota auto $716946,16 10/12"
    is_es = is_spanish_text(bill_text)
    assert is_es is True

    rendered = format_batch_bills_header(1, is_spanish=is_es)
    assert "Factura(s) Programada(s)" in rendered
    assert "Scheduled Bill(s)" not in rendered

    query_text = "Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"
    assert is_spanish_text(query_text) is True
    assert _is_query_or_command(query_text) is True
    assert fallback_regex_classify(query_text, default_currency="ARS").action == "query"
    assert fallback_regex_classify("me puedes decir cuanto pagamos de luz?", default_currency="ARS").action == "query"
    assert fallback_regex_classify("how much did i pay for car?", default_currency="USD").action == "query"
    assert fallback_regex_classify("how much did we pay for rent?", default_currency="USD").action == "query"

    # Word-boundary non-false-positives for English / non-query text
    assert is_spanish_text("autopay 50 USD") is False
    assert is_spanish_text("automatic transfer 100 USD") is False
    assert is_spanish_text("auto insurance 120 USD") is False
    assert _is_query_or_command("question about balance") is False
    assert _is_query_or_command("queso 500") is False


@pytest.mark.anyio
async def test_orchestrator_falls_back_to_pipeline_when_agent_returns_blank(agentic_orchestrator_db, monkeypatch):
    """When AgentService returns empty/whitespace, _route_query_with_fallback falls back to DecoupledQueryPipeline."""
    monkeypatch.setattr(settings, "ENABLE_AGENTIC_CORE", True)

    user_id = str(agentic_orchestrator_db["user_id"])
    mock_unified = UnifiedResult(action="query", concept="spending")

    with patch("src.services.ai_orchestrator.ExtractionService") as mock_extract_cls, \
         patch("src.services.agent.service.AgentService.run", new_callable=AsyncMock) as mock_agent_run, \
         patch("src.services.query.pipeline.DecoupledQueryPipeline.execute", new_callable=AsyncMock) as mock_pipeline_exec:

        mock_ext_instance = MagicMock()
        mock_ext_instance.classify_and_extract = AsyncMock(return_value=mock_unified)
        mock_extract_cls.return_value = mock_ext_instance
        mock_agent_run.return_value = {"response": "   "}
        mock_pipeline_exec.return_value = "Pipeline fallback result"

        orchestrator = AIOrchestrator()
        result = await orchestrator._orchestrate_impl(
            user_id=user_id,
            text="cuanto gaste este mes?",
            audio_file_id=None,
            chat_id=12345678,
            message_id=None,
            send_telegram=False,
            dry_run=False,
        )

        assert result["bot_response"] == "Pipeline fallback result"
        mock_agent_run.assert_awaited_once()
        mock_pipeline_exec.assert_awaited_once()


@pytest.mark.anyio
async def test_orchestrator_zero_amount_interrogative_and_reject_log_expense(agentic_orchestrator_db, monkeypatch):
    """Zero-amount interrogative with 'pague' is not hijacked by is_payment_claim, and reject_log_expense returns extraction error."""
    monkeypatch.setattr(settings, "ENABLE_AGENTIC_CORE", True)

    user_id = str(agentic_orchestrator_db["user_id"])
    mock_unified = UnifiedResult(action="log_transaction", amount=None, concept="auto")

    with patch("src.services.ai_orchestrator.ExtractionService") as mock_extract_cls, \
         patch("src.services.agent.service.AgentService.run", side_effect=RuntimeError("agent down")), \
         patch("src.services.query.pipeline.DecoupledQueryPipeline.execute", side_effect=RuntimeError("pipeline down")), \
         patch("src.services.ai_orchestrator.QueryService.parse_intent", new_callable=AsyncMock) as mock_parse_intent:

        mock_ext_instance = MagicMock()
        mock_ext_instance.classify_and_extract = AsyncMock(return_value=mock_unified)
        mock_extract_cls.return_value = mock_ext_instance
        mock_parse_intent.return_value = MagicMock(intent="log_expense")

        orchestrator = AIOrchestrator()
        result = await orchestrator._orchestrate_impl(
            user_id=user_id,
            text="cuanto pague de auto?",
            audio_file_id=None,
            chat_id=12345678,
            message_id=None,
            send_telegram=False,
            dry_run=False,
        )

        mock_parse_intent.assert_awaited_once()
        assert "No pude" in result["bot_response"] or "couldn't" in result["bot_response"].lower() or "monto" in result["bot_response"].lower() or "amount" in result["bot_response"].lower()
