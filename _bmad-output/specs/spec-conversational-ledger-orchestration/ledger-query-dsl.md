# Companion Contract: Encrypted Ledger Query DSL (`search_ledger`)

## 1. Purpose & Security Boundary

`search_ledger` is the read-only domain query tool exposed to `AgentService` (alongside existing fast macro tools `query_savings`, `query_cash_flow`, `query_bills`, and `query_history`) to answer arbitrary item-level, category-level, and custom-date financial inquiries over Fernet-encrypted `Transaction` and `ScheduledBill` records.

- **Server-Bound Tenant Isolation:** `family_id`, `user_id`, `default_currency`, and `timezone_name` are injected exclusively from server-authenticated `AgentContext`—never from LLM arguments.
- **Deterministic Math:** All aggregations execute in Python `Decimal`, strictly segregated by ISO currency code (`ARS`, `USD`, `EUR`, etc.).

---

## 2. Tool Input Schema (`QueryLedgerParams`)

| Field | Type | Default | Semantics |
| :--- | :--- | :--- | :--- |
| `start_date` | `Optional[str]` | `None` | Inclusive start date (`YYYY-MM-DD`) in household timezone; resolved before UTC SQL projection. |
| `end_date` | `Optional[str]` | `None` | Inclusive end date (`YYYY-MM-DD`) in household timezone; resolved to `23:59:59.999999` local -> UTC. |
| `timeframe` | `Optional[str]` | `"last_90_days"` | Named fallback window (`today`, `yesterday`, `this_week`, `last_week`, `this_month`, `last_month`, `last_90_days`, `last_6_months`, `this_year`, `all_time`) used when explicit `start_date`/`end_date` are omitted. |
| `tx_type` | `Literal["expense", "income", "all"]` | `"expense"` | Defaults strictly to `"expense"` so incomes (`Salary`) and FX `Exchange` inflows never contaminate spending queries. |
| `exclude_exchanges` | `bool` | `True` | Excludes `category == "Exchange"` swap legs when `tx_type == "expense"` unless the user explicitly asks about currency exchanges. |
| `categories` | `Optional[list[str]]` | `None` | Optional canonical category filters normalized via `resolve_category_alias()`; omitted when searching by concept so cross-category items (`Transport` vs `Rent/Bills`) are never dropped prematurely. |
| `search_terms` | `Optional[list[str]]` | `None` | Bilingual concept/merchant search phrases supplied by the LLM (e.g., `["cuota auto", "prendario", "seguro auto", "car installment"]`). |
| `exact_concepts` | `Optional[list[str]]` | `None` | Exact decrypted `concept` strings selected by the agent on Step 2 after inspecting `unmatched_distinct_concepts_in_window`. |
| `include_scheduled_bills` | `Literal["auto", "none", "pending_only", "paid_only", "all"]` | `"auto"` | `"auto"` includes `paid` bills in historical windows (deduplicated against `Transaction`) and `pending` bills when the window spans future dates. |
| `scope` | `Literal["family", "personal"]` | `"family"` | Filters decrypted records to `record.user_id == context.user_id` when `"personal"`. |
| `group_by` | `Literal["none", "month", "category", "concept"]` | `"month"` | Controls deterministic subtotal grouping returned in the envelope. |

---

## 3. Execution & Deduplication Pipeline

1. **Stage A — Timezone-Aware UTC Window & SQL Metadata Pushdown:**
   - Resolve `(start_utc, end_utc)` in `context.timezone_name`.
   - Query `Transaction` filtered by `Transaction.family_id == effective_family_id`, `timestamp BETWEEN start_utc AND end_utc`, and `Transaction.type == tx_type` (when `tx_type != "all"`), ordered by `timestamp DESC`, bounded by `MAX_DECRYPTED_RECORDS = 2000`.
   - When `include_scheduled_bills != "none"`, query `ScheduledBill` filtered by `ScheduledBill.family_id == effective_family_id` and `due_date BETWEEN start_utc AND end_utc` (with status filter matching `include_scheduled_bills`).
2. **Stage B — Settled-Bill Deduplication Rule:**
   - Build `tx_ids = {tx.id for tx in transactions}`.
   - Exclude any `ScheduledBill` row where `bill.status == "paid"` and `bill.paid_transaction_id in tx_ids` (or where `bill.paid_transaction_id is not None` and the linked transaction falls within the queried window), guaranteeing zero double-counting between settled obligations and ledger transactions.
   - When `tx_type == "expense"` and `exclude_exchanges is True` (and `"exchange"` not in `categories` or `search_terms`), filter out `tx.category == "Exchange"`.
3. **Stage C — Bilingual Morphological & Fuzzy Concept Matcher (`src/services/query/concept_matcher.py`):**
   - If `exact_concepts` is non-empty: match records where case/whitespace-normalized `record.concept` is in normalized `exact_concepts` (`100%` precision).
   - Else if `search_terms` is non-empty:
     1. **Normalization Order (Critical):** Lowercase -> strip punctuation -> tokenize -> remove bilingual stopwords (`de`, `del`, `la`, `el`, `los`, `las`, `por`, `para`, `en`, `mi`, `mis`, `the`, `of`, `for`, `my`, `a`, `an`) -> run `snowballstemmer` (`spanish` + `english` stemmers *before* stripping accents so Spanish suffix rules on `-ción`, `-ía`, `-é` fire accurately) -> Unicode NFKD ASCII accent-fold.
     2. **Subset False-Positive Guard:** Classify generic financial head-nouns (`cuot`, `pag`, `factur`, `vencimient`, `bill`, `payment`, `installment`, `fee`) as *weak tokens*. A candidate cannot score `>= 82` solely on weak-token overlap when the query term also contains a *strong modifier token* (e.g., `"aut"`, `"coche"`, `"gimnasi"`, `"luz"`).
     3. **Composite RapidFuzz Score:** Compute `max` across all `search_terms` using explicit normalized strings with `0.6 * fuzz.token_set_ratio(q_norm, c_norm) + 0.4 * fuzz.WRatio(q_norm, c_norm)` (`RapidFuzz >= 3.0` explicit normalization).
     4. Partition records into **Matched (`score >= 82.0`)** and **Ambiguous Candidates (`50.0 <= score < 82.0`)**.
4. **Stage D — Two-Step Distinct-Vocabulary Self-Correction Contract:**
   - Collect `distinct_concepts_in_window` (up to `80` unique decrypted concept strings with occurrence counts and categories, zero raw individual timestamps/user PII beyond concept label).
   - If `search_terms` was provided and `len(matched) == 0` (while `len(all_window_records) > 0`):
     - When invoked inside PydanticAI (`@agent.tool`), raise `ModelRetry` (bounded to `retries=2`) containing the compact JSON list of `distinct_concepts_in_window` and instructing the model: *"No lexical matches exceeded confidence threshold for {search_terms}. Inspect `distinct_concepts_in_window`: if one or more concepts semantically match the user's request (e.g., brand/financier aliases), re-call `search_ledger` passing `exact_concepts=[...]`; if none match, report $0 / no matching payments."*
     - When `len(matched) > 0` *and* `len(ambiguous) > 0`, return `matched` aggregates alongside `ambiguous_distinct_concepts` in the envelope so the agent can either include them via a second call or disclose the boundary clearly.

---

## 4. Deterministic Output Envelope (`LedgerQueryEnvelope`)

```json
{
  "status": "success",
  "tool": "search_ledger",
  "window": {"start_utc": "2026-09-02T03:00:00Z", "end_utc": "2026-12-01T23:59:59Z", "timezone": "America/Argentina/Buenos_Aires"},
  "filters_applied": {"tx_type": "expense", "search_terms": ["cuota auto"], "exact_concepts": null, "scope": "family"},
  "matched_count": 3,
  "totals_by_currency": {"ARS": "2150838.48"},
  "breakdown_by_group": [
    {"group": "2026-09", "totals_by_currency": {"ARS": "716946.16"}, "count": 1},
    {"group": "2026-10", "totals_by_currency": {"ARS": "716946.16"}, "count": 1},
    {"group": "2026-11", "totals_by_currency": {"ARS": "716946.16"}, "count": 1}
  ],
  "exemplars": [
    {"date": "2026-11-10", "concept": "Cuota auto", "amount": "716946.16", "currency": "ARS", "category": "Rent/Bills", "source": "transaction"}
  ],
  "exemplars_truncated": false,
  "ambiguous_distinct_concepts": []
}
```

- `exemplars` is capped at `10` most recent/relevant matched rows (`MAX_TOOL_EXEMPLARS = 10`) to respect `NFR20` token budgets while `totals_by_currency` and `breakdown_by_group` reflect **100% of matched rows**.
