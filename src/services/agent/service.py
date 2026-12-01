import logging
import asyncio
import os
from collections import OrderedDict
from typing import Optional, Dict, Any, List, Literal, Sequence
from uuid import UUID
from datetime import datetime, timezone

from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import ProcessHistory
from pydantic_ai.exceptions import (
    FallbackExceptionGroup,
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from pydantic_ai.messages import ModelMessage, ToolCallPart, ToolReturnPart
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.settings import ModelSettings

from src.core.config import settings
from src.services.query.service import QueryService
from src.services.agent.session_store import (
    HybridAgentSessionStore,
    get_agent_session_store,
    slice_atomic_user_turns,
)
from src.services.agent.tools import (
    CLANOMY_TOOLS_DECLARATIONS,
    AgentContext,
    QueryLedgerParams,
    execute_agent_tool,
    execute_search_ledger,
)

logger = logging.getLogger("clanomy.agent")

AGENT_SYSTEM_PROMPT = """You are Clanomy's intelligent financial assistant.
You help households and individuals track expenses, incomes, cash flow, and savings with clarity, accuracy, and empathy.

CRITICAL INSTRUCTIONS:
1. Always base financial figures strictly on data returned by your tools. NEVER invent or hallucinate amounts, balances, or transactions.
2. Tool Selection:
   - If the user asks about overall/cumulative savings, all-time balance, net worth, or how much money they have in total (e.g. "¿cuántos USD tengo en total?", "cuánto tengo ahorrado", "total balance"), call `query_savings`. If a specific currency was mentioned (e.g. USD, ARS, EUR), pass it in `currency`.
   - If the user asks about spending, incomes, or cash flow for a period (e.g. "este mes", "hoy", "esta semana", "last month"), call `query_cash_flow`.
   - If the user asks about bills, dues, or upcoming payments (e.g. "¿qué vence?", "facturas pendientes"), call `query_bills`.
   - If the user asks for a monthly comparison, 3-month trend, or recent history, call `query_history`.
   - If the user asks about a specific item, expense concept, merchant, installment, subscription, or custom date range (e.g. "cuotas del auto", "Plan Rombo", "últimos 90 días", "entre marzo y mayo"), ALWAYS call `search_ledger` with bilingual (Spanish and English) synonym-expanded `search_terms` (e.g. `["cuota auto", "car installment", "prendario", "auto"]`) and omit `categories` unless explicitly requested. If `search_ledger` returns `distinct_concepts_in_window`, inspect it and re-call `search_ledger(exact_concepts=[...])` for any semantic/brand aliases, or report $0 if none match.
3. Bilingual Support:
   - Respond in the language used by the user (Spanish or English).
4. Formatting:
   - Be concise, friendly, and direct. Keep answers between 2 and 4 sentences.
   - Use tasteful financial emojis (💰, 🏦, 📈, 💸, ⏰).
   - Format currencies clearly (e.g. "$450.00 USD", "$15,000.00 ARS").
"""


class _BoundedAgentSessionStore:
    """
    LRU-bounded conversation history store for multi-turn agent interactions (Story 26.2).
    Stores up to `max_turns` (default 6 messages = 3 user + 3 assistant turns) per session.
    Evicts oldest sessions when exceeding `max_sessions` (default 1,000) to guarantee bounded memory.
    Enforces a strict inactivity TTL (`ttl_seconds`, default 900s = 15 minutes) to ensure stale
    historical context decays and never pollutes subsequent independent conversation sessions.
    """
    def __init__(self, max_sessions: int = 1000, max_turns: int = 6, ttl_seconds: int = 900):
        self._sessions: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._max_sessions = max_sessions
        self._max_turns = max_turns
        self._ttl_seconds = ttl_seconds
        self._lock = asyncio.Lock()

    def _get_key(self, user_id: UUID, family_id: Optional[UUID]) -> str:
        return f"{family_id or 'none'}:{user_id}"

    async def get_history(self, user_id: UUID, family_id: Optional[UUID]) -> List[Dict[str, Any]]:
        async with self._lock:
            key = self._get_key(user_id, family_id)
            if key in self._sessions:
                session = self._sessions[key]
                last_active = session.get("last_activity")
                now = datetime.now(timezone.utc)
                if last_active and (now - last_active).total_seconds() > self._ttl_seconds:
                    logger.info(
                        f"[_BoundedAgentSessionStore] Session {key} expired after {self._ttl_seconds}s of inactivity. Flushing stale context."
                    )
                    del self._sessions[key]
                    return []
                self._sessions.move_to_end(key)
                return list(session.get("history", []))
            return []

    async def append_turn(self, user_id: UUID, family_id: Optional[UUID], user_text: str, assistant_text: str) -> None:
        async with self._lock:
            key = self._get_key(user_id, family_id)
            now = datetime.now(timezone.utc)
            if key not in self._sessions:
                if len(self._sessions) >= self._max_sessions:
                    self._sessions.popitem(last=False)
                self._sessions[key] = {
                    "history": [],
                    "last_activity": now
                }
            else:
                self._sessions.move_to_end(key)

            history = self._sessions[key]["history"]
            history.append({"role": "user", "parts": [{"text": user_text}]})
            history.append({"role": "model", "parts": [{"text": assistant_text}]})

            # Bounded sliding window
            if len(history) > self._max_turns:
                self._sessions[key]["history"] = history[-self._max_turns:]
            self._sessions[key]["last_activity"] = now

    async def clear_session(self, user_id: UUID, family_id: Optional[UUID] = None) -> None:
        async with self._lock:
            key = self._get_key(user_id, family_id)
            self._sessions.pop(key, None)


def _normalize_provider_name(name: Optional[str]) -> str:
    prov = (name or "").lower().strip()
    if prov in ("gemini", "google"):
        return "gemini"
    if prov in ("openai", "chatgpt"):
        return "openai"
    if prov == "ollama":
        return "ollama"
    if prov in ("groq", "cloud_ai", "openai_compatible"):
        return "groq"
    return "gemini"


def _resolve_provider_api_key(provider_name: str) -> Optional[str]:
    env_map = {
        "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "groq": ("GROQ_API_KEY",),
        "openai": ("OPENAI_API_KEY",),
    }
    for env_var in env_map.get(provider_name, ()):
        val = os.getenv(env_var)
        if val and val.strip():
            return val.strip()

    ai_key = (settings.AI_API_KEY or "").strip()
    if not ai_key:
        return None
    eff_provider = _normalize_provider_name(settings.effective_ai_provider)
    if provider_name == "gemini" and (ai_key.startswith("AIzaSy") or eff_provider == "gemini"):
        return ai_key
    if provider_name == "groq" and (ai_key.startswith("gsk_") or eff_provider == "groq"):
        return ai_key
    if provider_name == "openai" and (ai_key.startswith("sk-") or eff_provider == "openai"):
        return ai_key
    return None


def _build_single_model(provider_name: str, primary_provider: str) -> Optional[Model]:
    """Lazily construct a native PydanticAI Model for the given provider if credentials & SDK exist."""
    try:
        if provider_name == "gemini":
            api_key = _resolve_provider_api_key("gemini")
            if not api_key:
                return None
            from pydantic_ai.models.google import GoogleModel
            from pydantic_ai.providers.google import GoogleProvider as PydanticGoogleProvider

            model_name = (
                settings.AI_MODEL
                if primary_provider == "gemini" and settings.AI_MODEL and "gemini" in settings.AI_MODEL.lower()
                else "gemini-2.5-flash-lite"
            )
            return GoogleModel(model_name, provider=PydanticGoogleProvider(api_key=api_key))

        if provider_name == "groq":
            api_key = _resolve_provider_api_key("groq")
            if not api_key:
                return None
            from pydantic_ai.models.groq import GroqModel
            from pydantic_ai.providers.groq import GroqProvider as PydanticGroqProvider

            model_name = (
                settings.AI_MODEL
                if primary_provider == "groq"
                and settings.AI_MODEL
                and not any(tok in settings.AI_MODEL.lower() for tok in ("gemini", "gpt", "o1", "o3"))
                else "llama-3.3-70b-versatile"
            )
            return GroqModel(
                model_name,
                provider=PydanticGroqProvider(api_key=api_key),
                settings=ModelSettings(temperature=0.1, parallel_tool_calls=False),
            )

        if provider_name == "openai":
            api_key = _resolve_provider_api_key("openai")
            if not api_key:
                return None
            from pydantic_ai.models.openai import OpenAIChatModel
            from pydantic_ai.providers.openai import OpenAIProvider as PydanticOpenAIProvider

            model_name = (
                settings.AI_MODEL
                if primary_provider == "openai" and settings.AI_MODEL and "gpt" in settings.AI_MODEL.lower()
                else "gpt-4o-mini"
            )
            return OpenAIChatModel(model_name, provider=PydanticOpenAIProvider(api_key=api_key))

        if provider_name == "ollama":
            from pydantic_ai.models.ollama import OllamaModel
            from pydantic_ai.providers.ollama import OllamaProvider as PydanticOllamaProvider

            base_url = (settings.OLLAMA_BASE_URL or "http://localhost:11434").rstrip("/")
            if not base_url.endswith("/v1"):
                base_url = f"{base_url}/v1"
            model_name = settings.OLLAMA_MODEL or "llama3"
            return OllamaModel(model_name, provider=PydanticOllamaProvider(base_url=base_url))
    except ImportError as exc:
        logger.debug(f"[AgentService] Optional SDK unavailable for provider '{provider_name}': {exc}")
        return None
    except Exception as exc:
        logger.warning(f"[AgentService] Failed to initialize model for provider '{provider_name}': {exc}")
        return None
    return None


def build_fallback_model() -> Optional[Model]:
    """
    Build a PydanticAI FallbackModel ordered by settings.LLM_PROVIDER / settings.effective_ai_provider
    across available credentials (GoogleModel, GroqModel, OpenAIChatModel, OllamaModel).
    """
    raw_provider = getattr(settings, "LLM_PROVIDER", None) or settings.effective_ai_provider
    primary = _normalize_provider_name(raw_provider)

    cloud_order = [primary] if primary != "ollama" else []
    for candidate in ("gemini", "groq", "openai"):
        if candidate not in cloud_order:
            cloud_order.append(candidate)

    models: List[Model] = []
    for prov in cloud_order:
        built = _build_single_model(prov, primary)
        if built is not None:
            models.append(built)

    include_ollama = primary == "ollama" or bool(os.getenv("OLLAMA_BASE_URL"))
    if include_ollama:
        ollama_model = _build_single_model("ollama", primary)
        if ollama_model is not None:
            if primary == "ollama":
                models.insert(0, ollama_model)
            else:
                models.append(ollama_model)

    if not models:
        return None
    if len(models) == 1:
        return models[0]
    return FallbackModel(
        models[0],
        *models[1:],
        fallback_on=(ModelAPIError, ModelHTTPError),
    )


clanomy_agent: Agent[AgentContext, str] = Agent(
    deps_type=AgentContext,
    output_type=str,
    retries=2,
    defer_model_check=True,
    capabilities=[ProcessHistory(lambda msgs: slice_atomic_user_turns(msgs, max_user_turns=4))],
)


@clanomy_agent.tool
async def search_ledger(
    ctx: RunContext[AgentContext],
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    timeframe: Optional[str] = "last_90_days",
    tx_type: Literal["expense", "income", "all"] = "expense",
    exclude_exchanges: bool = True,
    categories: Optional[List[str]] = None,
    search_terms: Optional[List[str]] = None,
    exact_concepts: Optional[List[str]] = None,
    include_scheduled_bills: Literal["auto", "none", "pending_only", "paid_only", "all"] = "auto",
    scope: Literal["family", "personal"] = "family",
    group_by: Literal["none", "month", "category", "concept"] = "month",
) -> Dict[str, Any]:
    """Query encrypted transactions and scheduled bills by item, concept, merchant, or custom date window."""
    params = QueryLedgerParams(
        start_date=start_date,
        end_date=end_date,
        timeframe=timeframe,
        tx_type=tx_type,
        exclude_exchanges=exclude_exchanges,
        categories=categories,
        search_terms=search_terms,
        exact_concepts=exact_concepts,
        include_scheduled_bills=include_scheduled_bills,
        scope=scope,
        group_by=group_by,
    )
    return await execute_search_ledger(
        params=params,
        context=ctx.deps,
        query_service=ctx.deps.query_service,
        raise_on_retry=True,
    )


@clanomy_agent.tool
async def query_savings(
    ctx: RunContext[AgentContext],
    currency: Optional[str] = None,
    scope: Literal["family", "personal"] = "family",
) -> Dict[str, Any]:
    """Query all-time cumulative savings, net balance, or specific currency balance."""
    return await execute_agent_tool(
        tool_name="query_savings",
        args={"currency": currency, "scope": scope},
        context=ctx.deps,
        query_service=ctx.deps.query_service,
    )


@clanomy_agent.tool
async def query_cash_flow(
    ctx: RunContext[AgentContext],
    timeframe: str = "this_month",
    category: Optional[str] = None,
    currency: Optional[str] = None,
    scope: Literal["family", "personal"] = "family",
) -> Dict[str, Any]:
    """Query spending, incomes, and net cash flow for a specific calendar timeframe."""
    return await execute_agent_tool(
        tool_name="query_cash_flow",
        args={"timeframe": timeframe, "category": category, "currency": currency, "scope": scope},
        context=ctx.deps,
        query_service=ctx.deps.query_service,
    )


@clanomy_agent.tool
async def query_bills(
    ctx: RunContext[AgentContext],
    timeframe: str = "this_month",
    status: Literal["pending", "paid", "all"] = "pending",
    date: Optional[str] = None,
) -> Dict[str, Any]:
    """Query upcoming, pending, or paid scheduled bills."""
    return await execute_agent_tool(
        tool_name="query_bills",
        args={"timeframe": timeframe, "status": status, "date": date},
        context=ctx.deps,
        query_service=ctx.deps.query_service,
    )


@clanomy_agent.tool
async def query_history(
    ctx: RunContext[AgentContext],
    months: int = 3,
    scope: Literal["family", "personal"] = "family",
) -> Dict[str, Any]:
    """Query trailing multi-month income, expense, and net savings trend."""
    return await execute_agent_tool(
        tool_name="query_history",
        args={"months": months, "scope": scope},
        context=ctx.deps,
        query_service=ctx.deps.query_service,
    )


def _extract_tools_used(messages: Sequence[ModelMessage]) -> List[Dict[str, Any]]:
    """Extract tool call and return telemetry from PydanticAI new_messages()."""
    calls_by_id: Dict[str, Dict[str, Any]] = {}
    ordered_calls: List[Dict[str, Any]] = []

    for msg in messages:
        for part in msg.parts:
            if isinstance(part, ToolCallPart):
                entry: Dict[str, Any] = {
                    "name": part.tool_name,
                    "args": part.args_as_dict(),
                    "output": None,
                }
                if part.tool_call_id:
                    calls_by_id[part.tool_call_id] = entry
                ordered_calls.append(entry)
            elif isinstance(part, ToolReturnPart):
                if part.tool_call_id and part.tool_call_id in calls_by_id:
                    calls_by_id[part.tool_call_id]["output"] = part.content
    return ordered_calls


class AgentService:
    """
    Agentic Conversational Orchestrator.
    Uses PydanticAI (`pydantic-ai-slim`) with multi-provider FallbackModel,
    atomic turn-boundary ProcessHistory, and zero-knowledge domain tools
    behind a stable service facade.
    """

    def __init__(
        self,
        provider: Optional[Any] = None,
        query_service: Optional[QueryService] = None,
        session_store: Optional[Any] = None,
        ttl_seconds: int = 900,
        model: Optional[Model] = None,
    ):
        self.query_service = query_service or QueryService()
        if session_store is not None:
            self.session_store = session_store
        elif ttl_seconds == 900:
            self.session_store = get_agent_session_store()
        else:
            self.session_store = HybridAgentSessionStore(ttl_seconds=ttl_seconds)

        self._legacy_provider: Optional[Any] = None
        if model is not None:
            self.model: Optional[Model] = model
        elif provider is not None:
            if isinstance(provider, Model):
                self.model = provider
            else:
                self._legacy_provider = provider
                self.provider = provider
                self.model = None
        else:
            self.model = build_fallback_model()

    async def clear_session(self, user_id: UUID, family_id: Optional[UUID] = None) -> None:
        """Clears active conversation session history for the given user/family."""
        await self.session_store.clear_session(user_id, family_id)

    async def run(
        self,
        text: str,
        user_id: UUID,
        family_id: Optional[UUID] = None,
        user_name: Optional[str] = "You",
        family_name: Optional[str] = "Family",
        default_currency: Optional[str] = None,
        timezone_name: Optional[str] = None,
        is_spanish: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Executes an agentic interaction turn for the given user message with bounded multi-turn context.
        """
        if not text or not text.strip():
            return {"response": "Please provide a valid question or message.", "tools_used": []}

        eff_curr = default_currency or settings.DEFAULT_CURRENCY or "USD"
        eff_tz = timezone_name or settings.DEFAULT_TIMEZONE or "America/Argentina/Buenos_Aires"

        if is_spanish is None:
            from src.templates.telegram_messages import is_spanish_text
            is_spanish = is_spanish_text(text)

        context = AgentContext(
            user_id=user_id,
            family_id=family_id,
            user_name=user_name,
            family_name=family_name,
            default_currency=eff_curr,
            timezone_name=eff_tz,
            is_spanish=is_spanish,
            query_service=self.query_service,
        )

        ref_time = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        dynamic_system_prompt = (
            f"{AGENT_SYSTEM_PROMPT}\n\n"
            f"<system_context>\n"
            f"User: {user_name}\n"
            f"Household/Family: {family_name}\n"
            f"Default Workspace Currency: {eff_curr}\n"
            f"Active Timezone: {eff_tz}\n"
            f"Current Timestamp: {ref_time}\n"
            f"</system_context>"
        )

        final_text = ""
        tools_used: List[Dict[str, Any]] = []
        pydantic_result = None

        if self._legacy_provider is not None:
            async def _tool_executor(fn_name: str, fn_args: dict) -> dict:
                return await execute_agent_tool(
                    tool_name=fn_name,
                    args=fn_args,
                    context=context,
                    query_service=self.query_service,
                )

            chat_history = await self.session_store.get_history(user_id, family_id)
            logger.info(
                f"[AgentService] Running legacy provider turn for user {user_id} (history turns: {len(chat_history) // 2})"
            )
            try:
                final_text, tools_used = await self._legacy_provider.complete_chat_with_tools(
                    system_prompt=dynamic_system_prompt,
                    user_prompt=text,
                    tool_declarations=CLANOMY_TOOLS_DECLARATIONS,
                    tool_executor=_tool_executor,
                    chat_history=chat_history if chat_history else None,
                    temperature=0.2,
                    timeout=30.0,
                )
            except Exception as exc:
                logger.warning(
                    f"[AgentService] complete_chat_with_tools failed for user {user_id}: {exc}. Tripping Fallback Circuit Breaker.",
                    exc_info=True,
                )
                final_text = ""
                tools_used = []
        else:
            message_history: List[ModelMessage] = []
            if hasattr(self.session_store, "get_model_messages"):
                message_history = await self.session_store.get_model_messages(
                    user_id, family_id, max_user_turns=3
                )

            logger.info(
                f"[AgentService] Running PydanticAI turn for user {user_id} (history messages: {len(message_history)})"
            )

            if self.model is not None:
                try:
                    pydantic_result = await asyncio.wait_for(
                        clanomy_agent.run(
                            text,
                            model=self.model,
                            deps=context,
                            message_history=message_history or None,
                            instructions=dynamic_system_prompt,
                        ),
                        timeout=30.0,
                    )
                    final_text = pydantic_result.output or ""
                    tools_used = _extract_tools_used(pydantic_result.new_messages())
                except (
                    FallbackExceptionGroup,
                    UnexpectedModelBehavior,
                    TimeoutError,
                    asyncio.TimeoutError,
                ) as exc:
                    logger.warning(
                        "[AgentService] PydanticAI run failed; tripping Fallback Circuit Breaker",
                        extra={
                            "user_id": str(user_id),
                            "family_id": str(context.effective_family_id),
                            "error_type": type(exc).__name__,
                            "error": str(exc),
                        },
                        exc_info=True,
                    )
                    final_text = ""
                    tools_used = []
                except Exception as exc:
                    logger.warning(
                        "[AgentService] Unexpected PydanticAI error; tripping Fallback Circuit Breaker",
                        extra={
                            "user_id": str(user_id),
                            "family_id": str(context.effective_family_id),
                            "error_type": type(exc).__name__,
                            "error": str(exc),
                        },
                        exc_info=True,
                    )
                    final_text = ""
                    tools_used = []
            else:
                logger.warning(
                    "[AgentService] No LLM model configured; tripping Fallback Circuit Breaker",
                    extra={"user_id": str(user_id), "family_id": str(context.effective_family_id)},
                )

        # Fallback Circuit Breaker: If AI response is empty, whitespace, or aborted due to provider error
        if not final_text or not final_text.strip():
            logger.info(
                f"[AgentService] Fallback Circuit Breaker active for user {user_id}. Executing DecoupledQueryPipeline."
            )
            try:
                from src.services.query.pipeline import DecoupledQueryPipeline
                pipeline = DecoupledQueryPipeline()
                final_text = await pipeline.execute(
                    text=text,
                    family_id=context.effective_family_id,
                    user_id=user_id,
                    user_name=user_name or "You",
                    default_currency=eff_curr,
                    tz_name=eff_tz,
                    reference_time=datetime.now(timezone.utc),
                    is_spanish=is_spanish,
                )
            except Exception as pipe_err:
                logger.error(f"[AgentService] Fallback pipeline failed for user {user_id}: {pipe_err}")
                final_text = (
                    "No pude procesar tu consulta en este momento. Por favor, intenta nuevamente."
                    if is_spanish
                    else "I could not process your query at this moment. Please try again."
                )
            if final_text:
                await self.session_store.append_turn(user_id, family_id, text, final_text)
        else:
            if pydantic_result is not None and hasattr(self.session_store, "save_model_messages"):
                await self.session_store.save_model_messages(
                    user_id, family_id, pydantic_result.all_messages(), max_user_turns=3
                )
            else:
                await self.session_store.append_turn(user_id, family_id, text, final_text)

        return {
            "response": final_text,
            "tools_used": tools_used,
        }
