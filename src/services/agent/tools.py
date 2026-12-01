import json
import logging
import inspect
from collections import Counter, defaultdict
from decimal import Decimal
from typing import Optional, Literal, List, Dict, Any
from uuid import UUID
from datetime import datetime, timezone
from pydantic import BaseModel, Field

from src.core.config import settings
from src.services.query.service import QueryService
from src.services.query.models import (
    ParsedQueryIntent,
    QueryResult,
    DecryptedTransaction,
    DecryptedScheduledBill,
    resolve_category_alias,
)
from src.services.query.aggregator import aggregate_transactions
from src.services.query.concept_matcher import ConceptMatcher, normalize_exact_concept
from src.services.query.date_resolver import _get_zone_info, _parse_flexible_date

logger = logging.getLogger(__name__)

MAX_DECRYPTED_RECORDS = 2000
MAX_TOOL_EXEMPLARS = 10
MAX_DISTINCT_VOCABULARY = 80


async def _maybe_await(val: Any) -> Any:
    """Helper to safely handle both coroutines and synchronous returns from service calls or mocks."""
    if inspect.isawaitable(val):
        return await val
    return val


# ---------------------------------------------------------
# Tool Input Schemas
# ---------------------------------------------------------

class QuerySavingsParams(BaseModel):
    currency: Optional[str] = Field(
        default=None,
        description="Optional 3-letter currency code to check specific balance for, e.g. 'USD', 'ARS', 'EUR'."
    )
    scope: Literal["family", "personal"] = Field(
        default="family",
        description="Whether to query the whole family/household or only the caller's personal balance."
    )


class QueryCashFlowParams(BaseModel):
    timeframe: str = Field(
        default="this_month",
        description="Timeframe for the query: 'today', 'yesterday', 'this_week', 'last_week', 'this_month', 'last_month', or 'all_time'."
    )
    category: Optional[str] = Field(
        default=None,
        description="Optional expense or income category filter, e.g. 'Food/Drink', 'Transport', 'Rent/Bills'."
    )
    currency: Optional[str] = Field(
        default=None,
        description="Optional 3-letter currency code filter."
    )
    scope: Literal["family", "personal"] = Field(
        default="family",
        description="Whether to query household activity or only caller's personal transactions."
    )


class QueryBillsParams(BaseModel):
    timeframe: str = Field(
        default="this_month",
        description="Timeframe for upcoming bills: 'this_month', 'next_month', 'this_week', 'all', or a specific date/month like '11/11' or '2026-11-11'."
    )
    status: Literal["pending", "paid", "all"] = Field(
        default="pending",
        description="Status of bills to query."
    )
    date: Optional[str] = Field(
        default=None,
        description="Specific date to filter bills (e.g. '11/11', '2026-11-11')."
    )


class QueryHistoryParams(BaseModel):
    months: int = Field(
        default=3,
        ge=1,
        le=12,
        description="Number of trailing months to compare (default 3)."
    )
    scope: Literal["family", "personal"] = Field(
        default="family",
        description="Scope of the comparison."
    )


class QueryLedgerParams(BaseModel):
    start_date: Optional[str] = Field(
        default=None,
        description="Inclusive start date (YYYY-MM-DD) in household timezone."
    )
    end_date: Optional[str] = Field(
        default=None,
        description="Inclusive end date (YYYY-MM-DD) in household timezone."
    )
    timeframe: Optional[str] = Field(
        default="last_90_days",
        description="Named fallback window when explicit start_date/end_date are omitted."
    )
    tx_type: Literal["expense", "income", "all"] = Field(
        default="expense",
        description="Transaction polarity filter. Defaults to 'expense' so Salary and Exchange inflows never pollute spending totals."
    )
    exclude_exchanges: bool = Field(
        default=True,
        description="Excludes Exchange swap legs on default expense queries unless explicitly requested."
    )
    categories: Optional[List[str]] = Field(
        default=None,
        description="Optional canonical category filters normalized via resolve_category_alias()."
    )
    search_terms: Optional[List[str]] = Field(
        default=None,
        description="Bilingual concept/merchant search phrases (e.g. ['cuota auto', 'car installment'])."
    )
    exact_concepts: Optional[List[str]] = Field(
        default=None,
        description="Exact decrypted concept strings selected on Step 2 after inspecting distinct_concepts_in_window."
    )
    include_scheduled_bills: Literal["auto", "none", "pending_only", "paid_only", "all"] = Field(
        default="auto",
        description="Controls inclusion of ScheduledBill records with settled-bill deduplication."
    )
    scope: Literal["family", "personal"] = Field(
        default="family",
        description="Household or personal scope."
    )
    group_by: Literal["none", "month", "category", "concept"] = Field(
        default="month",
        description="Controls deterministic subtotal grouping returned in breakdown_by_group."
    )


class TransactionItemInput(BaseModel):
    amount: float = Field(..., gt=0, description="Amount of the transaction.")
    concept: str = Field(..., description="Clean merchant, concept, or description without filler verbs.")
    category: str = Field(default="Other", description="Standard financial category.")
    currency: Optional[str] = Field(default=None, description="3-letter currency code.")
    type: Literal["expense", "income"] = Field(default="expense", description="'expense' or 'income'.")
    due_date: Optional[str] = Field(default=None, description="YYYY-MM-DD date if scheduled future bill.")
    is_scheduled_bill: bool = Field(default=False, description="True if bill with future due date.")


class LogTransactionsParams(BaseModel):
    items: List[TransactionItemInput] = Field(..., min_length=1, description="List of 1 or more transactions to log.")
    is_exchange: bool = Field(default=False, description="True if this operation is a currency exchange.")


# ---------------------------------------------------------
# Declarative Gemini Tool Specifications
# ---------------------------------------------------------

CLANOMY_TOOLS_DECLARATIONS = [
    {
        "name": "query_savings",
        "description": "Query all-time cumulative savings, total net balance, or specific currency balances since inception. Call this whenever the user asks 'cuánto tengo en total', 'cuántos USD tengo', 'what is my total balance', or asks about overall accumulated money or savings.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "currency": {
                    "type": "STRING",
                    "description": "Optional 3-letter currency code, e.g. 'USD', 'ARS', 'EUR'."
                },
                "scope": {
                    "type": "STRING",
                    "enum": ["family", "personal"],
                    "description": "'family' for entire household, 'personal' for only caller's activity."
                }
            }
        }
    },
    {
        "name": "query_cash_flow",
        "description": "Query spending, incomes, net cash flow, or savings rate for a specific calendar timeframe (today, yesterday, this_week, this_month, last_month). Use when the user asks how much was spent, earned, or what the monthly/weekly balance is.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "timeframe": {
                    "type": "STRING",
                    "enum": ["today", "yesterday", "this_week", "last_week", "this_month", "last_month", "all_time"],
                    "description": "Calendar period to query."
                },
                "category": {
                    "type": "STRING",
                    "description": "Optional category filter, e.g. 'Food/Drink', 'Transport', 'Rent/Bills'."
                },
                "currency": {
                    "type": "STRING",
                    "description": "Optional 3-letter currency filter."
                },
                "scope": {
                    "type": "STRING",
                    "enum": ["family", "personal"],
                    "description": "'family' or 'personal'."
                }
            }
        }
    },
    {
        "name": "query_bills",
        "description": "Query upcoming, pending, or overdue scheduled bills and fixed expenses (e.g. rent, electricity, credit cards, subscriptions).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "timeframe": {
                    "type": "STRING",
                    "enum": ["this_month", "next_month", "this_week", "all"],
                    "description": "Timeframe of upcoming bills."
                },
                "status": {
                    "type": "STRING",
                    "enum": ["pending", "paid", "all"],
                    "description": "Status filter: 'pending', 'paid', or 'all'."
                }
            }
        }
    },
    {
        "name": "query_history",
        "description": "Query multi-month trailing history comparison (incomes, expenses, and net savings for the last 3 months). Use for questions asking for a monthly comparison, quarterly trend, or recent history.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "months": {
                    "type": "INTEGER",
                    "description": "Number of trailing months to compare (typically 3)."
                },
                "scope": {
                    "type": "STRING",
                    "enum": ["family", "personal"],
                    "description": "'family' or 'personal'."
                }
            }
        }
    },
    {
        "name": "search_ledger",
        "description": (
            "Search and deterministically aggregate decrypted transactions and scheduled bills by concept/merchant "
            "(bilingual Spanish/English with morphological stemming and fuzzy matching), category, or custom date range. "
            "Use this whenever the user asks about a specific expense concept, merchant, installment, subscription, "
            "or custom date range (e.g. 'cuotas del auto', 'Plan Rombo', 'last 90 days', 'between March and May'). "
            "Omit `categories` when searching by `search_terms` so cross-category items are not dropped prematurely. "
            "If the tool returns `distinct_concepts_in_window` because no lexical match met threshold, inspect the list "
            "and re-call `search_ledger` with `exact_concepts=[...]` for any semantic/brand aliases, or report $0 if none match."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "start_date": {
                    "type": "STRING",
                    "description": "Optional inclusive start date (YYYY-MM-DD) in household timezone."
                },
                "end_date": {
                    "type": "STRING",
                    "description": "Optional inclusive end date (YYYY-MM-DD) in household timezone."
                },
                "timeframe": {
                    "type": "STRING",
                    "enum": [
                        "today", "yesterday", "this_week", "last_week",
                        "this_month", "last_month", "last_90_days",
                        "last_6_months", "this_year", "all_time"
                    ],
                    "description": "Named fallback window when start_date/end_date are omitted (defaults to 'last_90_days')."
                },
                "tx_type": {
                    "type": "STRING",
                    "enum": ["expense", "income", "all"],
                    "description": "Defaults strictly to 'expense' so Salary and Exchange inflows do not pollute spending totals."
                },
                "exclude_exchanges": {
                    "type": "BOOLEAN",
                    "description": "Defaults to true to exclude Exchange swap legs on expense queries."
                },
                "categories": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Optional canonical category filters. Omit when searching by concept."
                },
                "search_terms": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Bilingual concept/merchant search phrases (e.g. ['cuota auto', 'car installment'])."
                },
                "exact_concepts": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Exact decrypted concept strings selected on Step 2 from distinct_concepts_in_window."
                },
                "include_scheduled_bills": {
                    "type": "STRING",
                    "enum": ["auto", "none", "pending_only", "paid_only", "all"],
                    "description": "Controls inclusion of ScheduledBill records (defaults to 'auto')."
                },
                "scope": {
                    "type": "STRING",
                    "enum": ["family", "personal"],
                    "description": "'family' or 'personal'."
                },
                "group_by": {
                    "type": "STRING",
                    "enum": ["none", "month", "category", "concept"],
                    "description": "Grouping for deterministic subtotals (defaults to 'month')."
                }
            }
        }
    }
]


# ---------------------------------------------------------
# Tool Executor Engine
# ---------------------------------------------------------

class AgentContext(BaseModel):
    user_id: UUID
    family_id: Optional[UUID] = None
    user_name: Optional[str] = "You"
    family_name: Optional[str] = "Family"
    default_currency: str = "USD"
    timezone_name: str = "America/Argentina/Buenos_Aires"
    is_spanish: bool = False
    query_service: Optional[Any] = Field(default=None, exclude=True)

    @property
    def effective_family_id(self) -> UUID:
        """Resolve effective tenant ID, falling back to user_id for solo/dry-run invocations."""
        return self.family_id or self.user_id


def _resolve_ledger_window(
    params: QueryLedgerParams,
    qs: QueryService,
    tz_name: str,
    ref_time: datetime,
) -> tuple[Optional[datetime], Optional[datetime]]:
    """Resolve explicit start_date/end_date in household timezone or fallback timeframe."""
    tz = _get_zone_info(tz_name, ref_time)
    ref_local = ref_time.astimezone(tz) if ref_time.tzinfo else ref_time.replace(tzinfo=timezone.utc).astimezone(tz)

    if params.start_date or params.end_date:
        start_utc: Optional[datetime] = None
        end_utc: Optional[datetime] = None
        if params.start_date:
            fd = _parse_flexible_date(params.start_date, ref_local.year)
            if not fd:
                raise ValueError("Invalid calendar date")
            try:
                start_utc = datetime(fd[0], fd[1], fd[2], 0, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)
            except ValueError as exc:
                raise ValueError("Invalid calendar date") from exc
        if params.end_date:
            fd = _parse_flexible_date(params.end_date, ref_local.year)
            if not fd:
                raise ValueError("Invalid calendar date")
            try:
                end_utc = datetime(fd[0], fd[1], fd[2], 23, 59, 59, 999999, tzinfo=tz).astimezone(timezone.utc)
            except ValueError as exc:
                raise ValueError("Invalid calendar date") from exc
        if start_utc and not end_utc:
            end_local = start_utc.astimezone(tz).replace(hour=23, minute=59, second=59, microsecond=999999)
            end_utc = end_local.astimezone(timezone.utc)
        elif end_utc and not start_utc:
            start_local = end_utc.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
            start_utc = start_local.astimezone(timezone.utc)
        if start_utc and end_utc and start_utc > end_utc:
            raise ValueError("start_date must be on or before end_date")
        return start_utc, end_utc

    tf = params.timeframe or "last_90_days"
    if tf == "all_time":
        return None, None
    return qs._resolve_date_range(tf, None, None, ref_time, tz_name=tz_name)


def _format_decimal(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01")))


def _build_distinct_vocabulary(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build up to MAX_DISTINCT_VOCABULARY unique concept summaries without raw PII timestamps."""
    counts: Counter[str] = Counter()
    categories: Dict[str, str] = {}
    for rec in records:
        concept = rec["concept"]
        counts[concept] += 1
        if concept not in categories:
            categories[concept] = rec["category"]

    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0].lower()))
    return [
        {"concept": concept, "count": count, "category": categories[concept]}
        for concept, count in ranked[:MAX_DISTINCT_VOCABULARY]
    ]


async def execute_search_ledger(
    params: QueryLedgerParams,
    context: AgentContext,
    query_service: Optional[QueryService] = None,
    raise_on_retry: bool = False,
    reference_time: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Execute the bilingual encrypted ledger query DSL (Stages A-D) with
    settled-bill deduplication, ConceptMatcher, Decimal math, and two-step self-correction.
    """
    qs = query_service or QueryService()
    ref_time = reference_time or datetime.now(timezone.utc)
    tz = _get_zone_info(context.timezone_name, ref_time)

    # Stage A: Timezone-aware UTC window & SQL metadata pushdown
    start_utc, end_utc = _resolve_ledger_window(params, qs, context.timezone_name, ref_time)
    sql_tx_type = None if params.tx_type == "all" else params.tx_type

    transactions = await _maybe_await(
        qs._fetch_and_decrypt_transactions(
            context.effective_family_id,
            start_utc,
            end_utc,
            None,
            None,
            None,
            tx_type=sql_tx_type,
        )
    )
    transactions = list(transactions)[:MAX_DECRYPTED_RECORDS]
    if sql_tx_type is not None:
        transactions = [t for t in transactions if t.type == sql_tx_type]
    if params.scope == "personal":
        transactions = [t for t in transactions if t.user_id == context.user_id]

    bills: List[DecryptedScheduledBill] = []
    remaining_budget = max(0, MAX_DECRYPTED_RECORDS - len(transactions))
    if params.include_scheduled_bills != "none" and params.tx_type != "income" and remaining_budget > 0:
        if params.include_scheduled_bills == "pending_only":
            bill_status = "pending"
        elif params.include_scheduled_bills == "paid_only":
            bill_status = "paid"
        elif params.include_scheduled_bills == "all":
            bill_status = "all"
        else:
            # "auto": paid bills in historical windows; also pending if window spans future
            spans_future = end_utc is None or end_utc > ref_time
            bill_status = "all" if spans_future else "paid"

        bills = await _maybe_await(
            qs._fetch_and_decrypt_scheduled_bills(
                context.effective_family_id, start_utc, end_utc, bill_status
            )
        )
        bills = list(bills)[:remaining_budget]
        if params.scope == "personal":
            bills = [b for b in bills if b.user_id == context.user_id]

    # Stage B: Settled-bill deduplication & Exchange isolation
    tx_ids = {t.id for t in transactions}
    deduped_bills = [
        b for b in bills
        if not (b.status == "paid" and b.paid_transaction_id is not None and b.paid_transaction_id in tx_ids)
    ]

    exchange_requested = (
        any((c or "").strip().lower() == "exchange" for c in (params.categories or []))
        or any(
            any(kw in (s or "").lower() for kw in ("exchange", "cambio", "divisa"))
            for s in (params.search_terms or [])
        )
        or any(
            any(kw in (s or "").lower() for kw in ("exchange", "cambio", "divisa"))
            for s in (params.exact_concepts or [])
        )
    )

    if params.tx_type == "expense" and params.exclude_exchanges and not exchange_requested:
        transactions = [t for t in transactions if (t.category or "").strip().lower() != "exchange"]
        deduped_bills = [b for b in deduped_bills if (b.category or "").strip().lower() != "exchange"]

    # Optional canonical category filter
    if params.categories:
        raw_lower = {(c or "").strip().lower() for c in params.categories if c and c.strip()}
        norm_cats = set()
        for c in params.categories:
            if not c or not c.strip():
                continue
            resolved = resolve_category_alias(c)
            if resolved and (resolved != "Other" or c.strip().lower() in ("other", "otros", "otro")):
                norm_cats.add(resolved)
        transactions = [
            t for t in transactions
            if t.category in norm_cats or (t.category or "").strip().lower() in raw_lower
        ]
        deduped_bills = [
            b for b in deduped_bills
            if b.category in norm_cats or (b.category or "").strip().lower() in raw_lower
        ]

    # Unify records into uniform shape
    all_window_records: List[Dict[str, Any]] = []
    for t in transactions:
        dt = t.timestamp if t.timestamp.tzinfo else t.timestamp.replace(tzinfo=timezone.utc)
        all_window_records.append({
            "date_dt": dt,
            "concept": t.concept,
            "amount": Decimal(str(t.amount)),
            "currency": (t.currency or context.default_currency or "USD").upper(),
            "category": t.category,
            "source": "transaction",
        })
    for b in deduped_bills:
        dt = b.due_date if b.due_date.tzinfo else b.due_date.replace(tzinfo=timezone.utc)
        all_window_records.append({
            "date_dt": dt,
            "concept": b.concept,
            "amount": Decimal(str(b.amount)),
            "currency": (b.currency or context.default_currency or "USD").upper(),
            "category": b.category,
            "source": "scheduled_bill",
        })

    distinct_vocab = _build_distinct_vocabulary(all_window_records)
    window_meta = {
        "start_utc": start_utc.isoformat() if start_utc else None,
        "end_utc": end_utc.isoformat() if end_utc else None,
        "timezone": context.timezone_name,
    }
    filters_meta = {
        "tx_type": params.tx_type,
        "search_terms": params.search_terms,
        "exact_concepts": params.exact_concepts,
        "scope": params.scope,
    }

    # Stage C: Exact or Bilingual Morphological + RapidFuzz Concept Matching
    ambiguous_distinct_concepts: List[Dict[str, Any]] = []
    norm_exact = {normalize_exact_concept(c) for c in (params.exact_concepts or []) if c and c.strip()}
    if norm_exact:
        matched_records = [
            r for r in all_window_records
            if normalize_exact_concept(r["concept"]) in norm_exact
        ]
    elif params.search_terms:
        matcher = ConceptMatcher()
        matched_map, ambiguous_map = matcher.match_concepts(
            params.search_terms,
            [r["concept"] for r in all_window_records],
        )
        matched_records = [r for r in all_window_records if r["concept"] in matched_map]

        ambiguous_counts: Counter[str] = Counter(
            r["concept"] for r in all_window_records if r["concept"] in ambiguous_map
        )
        for concept, res in sorted(ambiguous_map.items(), key=lambda kv: (-kv[1].score, kv[0].lower())):
            cat = next((r["category"] for r in all_window_records if r["concept"] == concept), "Other")
            ambiguous_distinct_concepts.append({
                "concept": concept,
                "count": ambiguous_counts[concept],
                "category": cat,
                "score": res.score,
            })
        ambiguous_distinct_concepts = ambiguous_distinct_concepts[:MAX_DISTINCT_VOCABULARY]
    else:
        matched_records = all_window_records

    # Stage D: Two-Step Distinct-Vocabulary Self-Correction
    if params.search_terms and not norm_exact and len(matched_records) == 0 and len(all_window_records) > 0:
        retry_msg = (
            f"No lexical matches exceeded confidence threshold for {params.search_terms}. "
            "Inspect `distinct_concepts_in_window`: if one or more concepts semantically match "
            "the user's request (e.g., brand/financier aliases), re-call `search_ledger` passing "
            "`exact_concepts=[...]`; if none match, report $0 / no matching payments."
        )
        if raise_on_retry:
            from pydantic_ai import ModelRetry
            raise ModelRetry(json.dumps({
                "message": retry_msg,
                "distinct_concepts_in_window": distinct_vocab,
            }))
        return {
            "status": "retry_required",
            "tool": "search_ledger",
            "window": window_meta,
            "filters_applied": filters_meta,
            "retry_prompt": retry_msg,
            "distinct_concepts_in_window": distinct_vocab,
            "matched_count": 0,
            "totals_by_currency": {},
            "breakdown_by_group": [],
            "exemplars": [],
            "exemplars_truncated": False,
            "ambiguous_distinct_concepts": ambiguous_distinct_concepts,
        }

    # Deterministic Decimal Aggregation
    totals_dec: Dict[str, Decimal] = defaultdict(Decimal)
    group_totals: Dict[str, Dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    group_counts: Counter[str] = Counter()

    for rec in matched_records:
        curr = rec["currency"]
        amt = rec["amount"]
        totals_dec[curr] += amt

        if params.group_by != "none":
            if params.group_by == "month":
                gkey = rec["date_dt"].astimezone(tz).strftime("%Y-%m")
            elif params.group_by == "category":
                gkey = rec["category"]
            else:  # "concept"
                gkey = rec["concept"]
            group_totals[gkey][curr] += amt
            group_counts[gkey] += 1

    totals_by_currency = {curr: _format_decimal(amt) for curr, amt in sorted(totals_dec.items())}

    breakdown_by_group: List[Dict[str, Any]] = []
    if params.group_by != "none":
        for gkey in sorted(group_totals.keys()):
            breakdown_by_group.append({
                "group": gkey,
                "totals_by_currency": {
                    curr: _format_decimal(amt) for curr, amt in sorted(group_totals[gkey].items())
                },
                "count": group_counts[gkey],
            })

    sorted_matched = sorted(matched_records, key=lambda r: r["date_dt"], reverse=True)
    exemplars_truncated = len(sorted_matched) > MAX_TOOL_EXEMPLARS
    exemplars = [
        {
            "date": r["date_dt"].astimezone(tz).strftime("%Y-%m-%d"),
            "concept": r["concept"],
            "amount": _format_decimal(r["amount"]),
            "currency": r["currency"],
            "category": r["category"],
            "source": r["source"],
        }
        for r in sorted_matched[:MAX_TOOL_EXEMPLARS]
    ]

    return {
        "status": "success",
        "tool": "search_ledger",
        "window": window_meta,
        "filters_applied": filters_meta,
        "matched_count": len(matched_records),
        "totals_by_currency": totals_by_currency,
        "breakdown_by_group": breakdown_by_group,
        "exemplars": exemplars,
        "exemplars_truncated": exemplars_truncated,
        "ambiguous_distinct_concepts": ambiguous_distinct_concepts,
    }


async def execute_agent_tool(
    tool_name: str,
    args: Dict[str, Any],
    context: AgentContext,
    query_service: Optional[QueryService] = None,
    raise_on_retry: bool = False,
) -> Dict[str, Any]:
    """
    Executes a verified tool against Clanomy domain services in-memory,
    decrypting AES-GCM records securely and returning typed data.
    """
    qs = query_service or QueryService()
    effective_curr = context.default_currency or settings.DEFAULT_CURRENCY or "USD"

    try:
        if tool_name == "query_savings":
            params = QuerySavingsParams(**args)
            target_curr = (params.currency or "").upper().strip() or None
            is_personal = params.scope == "personal"

            all_txs = await _maybe_await(qs._fetch_and_decrypt_transactions(
                context.effective_family_id, None, None, None, None, None
            ))
            if is_personal:
                all_txs = [t for t in all_txs if t.user_id == context.user_id]

            agg = aggregate_transactions(
                transactions=all_txs,
                timeframe="all_time",
                primary_currency=effective_curr,
                calculate_daily=False
            )

            positions = agg.net_currency_positions or {}
            single_curr_balance = agg.net_balance

            # If user asked for a specific currency (e.g. USD)
            specific_balance = None
            if target_curr:
                if target_curr in positions:
                    specific_balance = positions[target_curr]
                elif agg.primary_currency == target_curr and len(positions) <= 1:
                    specific_balance = single_curr_balance
                else:
                    specific_balance = 0.0

            return {
                "status": "success",
                "tool": "query_savings",
                "scope": params.scope,
                "requested_currency": target_curr,
                "specific_currency_balance": specific_balance,
                "primary_currency": agg.primary_currency,
                "net_balance_primary": single_curr_balance,
                "lifetime_incomes": agg.income_currency_totals,
                "lifetime_expenses": agg.expense_currency_totals,
                "currency_positions": positions,
                "total_transactions": agg.transaction_count
            }

        elif tool_name == "query_cash_flow":
            params = QueryCashFlowParams(**args)
            tf = params.timeframe
            is_personal = params.scope == "personal"

            ref_time = datetime.now(timezone.utc)
            start_t, end_t = qs._resolve_date_range(tf, None, None, ref_time, tz_name=context.timezone_name)

            all_txs = await _maybe_await(qs._fetch_and_decrypt_transactions(
                context.effective_family_id, start_t, end_t, params.category, None, None
            ))
            if is_personal:
                all_txs = [t for t in all_txs if t.user_id == context.user_id]

            agg = aggregate_transactions(
                transactions=all_txs,
                timeframe=tf,
                start_time=start_t,
                end_time=end_t,
                primary_currency=effective_curr,
                calculate_daily=False
            )

            return {
                "status": "success",
                "tool": "query_cash_flow",
                "timeframe": tf,
                "scope": params.scope,
                "primary_currency": agg.primary_currency,
                "total_income": agg.total_income,
                "total_expenses": agg.total_expenses,
                "net_balance": agg.net_balance,
                "savings_rate_pct": agg.savings_rate,
                "income_by_currency": agg.income_currency_totals,
                "expense_by_currency": agg.expense_currency_totals,
                "top_expense_categories": agg.expense_category_breakdown,
                "transaction_count": agg.transaction_count
            }

        elif tool_name == "query_bills":
            params = QueryBillsParams(**args)
            ref_time = datetime.now(timezone.utc)
            tf = params.date or params.timeframe
            start_t, end_t = qs._resolve_date_range(tf, None, None, ref_time, tz_name=context.timezone_name, future_inclusive=True)

            status_filter = None if params.status == "all" else params.status
            bills = await _maybe_await(qs._fetch_and_decrypt_scheduled_bills(
                context.effective_family_id, start_t, end_t, status_filter
            ))

            bills_data = [
                {
                    "concept": b.concept,
                    "amount": b.amount,
                    "currency": b.currency,
                    "due_date": b.due_date.strftime("%Y-%m-%d") if b.due_date else None,
                    "status": b.status,
                    "category": b.category
                }
                for b in bills
            ]

            total_pending = sum(b.amount for b in bills if b.status == "pending" and b.currency == effective_curr)

            return {
                "status": "success",
                "tool": "query_bills",
                "timeframe": params.timeframe,
                "status_filter": params.status,
                "count": len(bills),
                "total_pending_primary": round(total_pending, 2),
                "primary_currency": effective_curr,
                "bills": bills_data
            }

        elif tool_name == "query_history":
            params = QueryHistoryParams(**args)
            from src.services.query.date_resolver import resolve_trailing_months
            ref_time = datetime.now(timezone.utc)
            trailing = resolve_trailing_months(n=params.months, reference_time=ref_time, tz_name=context.timezone_name)

            overall_start = trailing[0][2]
            overall_end = trailing[-1][3]

            all_txs = await _maybe_await(qs._fetch_and_decrypt_transactions(
                context.effective_family_id, overall_start, overall_end, None, None, None
            ))
            if params.scope == "personal":
                all_txs = [t for t in all_txs if t.user_id == context.user_id]

            months_summary = []
            for y, m, s_utc, e_utc in trailing:
                m_txs = [
                    t for t in all_txs
                    if s_utc <= (t.timestamp if t.timestamp.tzinfo else t.timestamp.replace(tzinfo=timezone.utc)) <= e_utc
                ]
                m_agg = aggregate_transactions(m_txs, timeframe=f"{y}_{m:02d}", primary_currency=effective_curr, calculate_daily=False)
                months_summary.append({
                    "year": y,
                    "month": m,
                    "income": m_agg.total_income,
                    "expenses": m_agg.total_expenses,
                    "net": m_agg.net_balance,
                    "savings_rate_pct": m_agg.savings_rate,
                    "currency": effective_curr
                })

            overall_agg = aggregate_transactions(all_txs, timeframe="overall_trailing", primary_currency=effective_curr, calculate_daily=False)

            return {
                "status": "success",
                "tool": "query_history",
                "months_count": params.months,
                "months": months_summary,
                "overall_trailing_incomes": overall_agg.total_income,
                "overall_trailing_expenses": overall_agg.total_expenses,
                "overall_trailing_net": overall_agg.net_balance,
                "overall_savings_rate_pct": overall_agg.savings_rate,
                "primary_currency": effective_curr
            }

        elif tool_name == "search_ledger":
            params = QueryLedgerParams(**args)
            return await execute_search_ledger(
                params=params,
                context=context,
                query_service=qs,
                raise_on_retry=raise_on_retry,
            )

        else:
            return {
                "status": "error",
                "tool": tool_name,
                "message": f"Unknown tool: '{tool_name}'",
                "error": {
                    "code": "UNKNOWN_TOOL",
                    "message": f"The tool '{tool_name}' is not recognized.",
                    "recovery_hint": "Select one of the valid registered tools: query_savings, query_cash_flow, query_bills, query_history, search_ledger."
                }
            }

    except Exception as e:
        from pydantic_ai import ModelRetry
        if isinstance(e, ModelRetry):
            raise
        logger.error(f"Error executing agent tool '{tool_name}': {e}", exc_info=True)
        from pydantic import ValidationError
        if isinstance(e, ValidationError):
            code = "INVALID_PARAMETERS"
            hint = "Verify tool arguments match the schema parameters (valid ISO currency, valid timeframe, or numeric constraints)."
            msg = f"Parameter validation failed for tool '{tool_name}'."
        else:
            code = "EXECUTION_FAILURE"
            hint = "The domain query encountered an error. Try adjusting timeframe or checking if relevant records exist."
            msg = f"Failed to execute tool '{tool_name}': {type(e).__name__}"

        return {
            "status": "error",
            "tool": tool_name,
            "message": msg,
            "error": {
                "code": code,
                "message": msg,
                "recovery_hint": hint
            }
        }
