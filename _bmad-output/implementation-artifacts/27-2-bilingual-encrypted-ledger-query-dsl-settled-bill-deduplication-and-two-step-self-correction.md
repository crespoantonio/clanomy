---
story_id: "27.2"
epic_id: "27"
title: "Bilingual Encrypted Ledger Query DSL, Settled-Bill Deduplication & Two-Step Self-Correction"
status: "done"
baseline_commit: "43178cfa893a14f71adfda2da9ee07abb3da7650"
priority: "high"
author: "Winston, Amelia, Dr. Quinn & Mary"
date: "2026-12-01"
spec_ref: "_bmad-output/specs/spec-conversational-ledger-orchestration/ledger-query-dsl.md"
---

# Story 27.2: Bilingual Encrypted Ledger Query DSL (`search_ledger`), Settled-Bill Deduplication & Two-Step Self-Correction

## 1. Overview & Context

None of Clanomy's existing 4 agent tools (`query_savings`, `query_cash_flow`, `query_bills`, `query_history` in `src/services/agent/tools.py`) accept a `concept`/merchant filter or custom `start_date..end_date` / `last_90_days` window, and `DatasetRouter` suffered from four compounding bugs:
1. Missing `tx_type="expense"` filter (summing `Salary` and `Exchange` into spending totals).
2. Zero Spanish plural/stem normalization (`"cuotas de autos"` vs `"Cuota auto"` yielded 0 token overlap).
3. Double-counting settled `ScheduledBill` (`status='paid'`) rows alongside their linked `Transaction` (`paid_transaction_id`).
4. Blindness to cross-lingual terms or opaque financier names (*"Plan Rombo"*, *"VW Financial"*).

This story implements `ConceptMatcher` (`src/services/query/concept_matcher.py`) and the `search_ledger` DSL tool (`src/services/agent/tools.py`) per `_bmad-output/specs/spec-conversational-ledger-orchestration/ledger-query-dsl.md`.

---

## 2. User Story & Acceptance Criteria

### User Story
As a Clanomy User,  
I want to ask historical or projected questions about any specific expense concept, merchant, or custom date range in Spanish or English (even with plurals, accents, typos, or brand aliases like *"Plan Rombo"*),  
So that I always get the exact mathematical sum and itemized breakdown of that obligation without salaries, currency exchanges, or double-counted bills polluting the total.

### Acceptance Criteria
- [x] **AC 27.2.1 (`QueryLedgerParams` & Metadata SQL Pushdown):** Implement `QueryLedgerParams` and `search_ledger` in `src/services/agent/tools.py` supporting `start_date`, `end_date`, `timeframe` (including `last_90_days`, `last_6_months`, `this_year`), `tx_type="expense"` default, `exclude_exchanges=True` default, normalized `categories`, `search_terms`, `exact_concepts`, `include_scheduled_bills="auto"`, `scope`, and `group_by` (`month` | `category` | `concept` | `none`), bounded by `MAX_DECRYPTED_RECORDS = 2000`.
- [x] **AC 27.2.2 (Settled-Bill Deduplication & Exchange Isolation):** Exclude `ScheduledBill` rows with `status == "paid"` whose `paid_transaction_id` matches a `Transaction` in the ledger (preventing double-counting), and exclude `category == "Exchange"` swap legs on default expense queries unless explicitly requested.
- [x] **AC 27.2.3 (`ConceptMatcher` Morphological + RapidFuzz Engine):** Create `src/services/query/concept_matcher.py` implementing lowercase + punctuation stripping + bilingual stopword removal + `snowballstemmer` (`spanish` & `english` executed *before* NFKD accent folding) + weak-head-noun subset guard (so `"cuota"` alone never matches `"Cuota gimnasio"` when paired with `"auto"`) + explicit `RapidFuzz >= 3.0` scoring (`0.6 * token_set_ratio + 0.4 * WRatio`, `cutoff >= 82.0`).
- [x] **AC 27.2.4 (Two-Step Distinct-Vocabulary Self-Correction):** When `search_terms` yields `0` confident matches in a non-empty window, return/raise `ModelRetry` (bounded `retries=2`) carrying up to `80` `distinct_concepts_in_window` (concept string + count + category) instructing the agent to re-call `search_ledger(exact_concepts=[...])` if semantic aliases exist or report zero matches otherwise.
- [x] **AC 27.2.5 (`Decimal` Precision & Bounded Exemplars):** Compute `totals_by_currency` and `breakdown_by_group` strictly using Python `Decimal` segregated by ISO currency, capping `exemplars` at `10` rows (`NFR20`).
- [x] **AC 27.2.6 (Unit Tests):** Add comprehensive unit tests in `tests/unit/test_concept_matcher.py` and `tests/unit/test_search_ledger_tool.py` covering `"cuotas de autos"` <-> `"Cuota auto"`, `"Cuota gimnasio"` non-match, settled-bill deduplication, `Exchange`/`Salary` exclusion, and `"Plan Rombo"` two-step `exact_concepts` resolution.


## Review Triage Log

| Layer | Finding | Verdict | Route | Evidence |
|---|---|---|---|---|
| edge-case-hunter / blind-hunter | `_resolve_ledger_window` crashes on invalid calendar dates (`2026-02-30`), silently falls back to `all_time` on unparseable dates, and allows `start_date > end_date` | medium | patch | Verified in `tools.py:229-246`; patched to raise `ValueError` on invalid/unparseable dates and inverted ranges. |
| edge-case-hunter / blind-hunter | `exchange_requested` ignores `params.exact_concepts`, breaking Step 2 `Exchange` queries | medium | patch | Verified in `tools.py:341-350`; patched to include `params.exact_concepts`. |
| edge-case-hunter | Unrecognized `params.categories` map to `"Other"` via `resolve_category_alias` | medium | patch | Verified in `tools.py:353-363`; patched to exclude `"Other"` fallback unless raw input was `"other"`/`"otros"`/`"otro"`. |
| edge-case-hunter | Blank `exact_concepts` (`[""]`) bypasses Stage D `retry_required` | low | patch | Verified in `tools.py:403-433`; patched to compute `norm_exact` before Stages C & D. |
| edge-case-hunter / blind-hunter | `ConceptMatcher.score_pair` hardcodes `49.0` ignoring custom `ambiguous_cutoff <= 49.0` | low | patch | Verified in `concept_matcher.py:744`; patched to `min(49.0, self.ambiguous_cutoff - 1.0)`. |
| verification-gap / blind-hunter | `resolve_date_range` `"this_year"` / `"este_ano"` / `"este_año"` branch has no test coverage | medium | patch | Pre-verified by verification-gap; added `test_this_year_timezone_window` in `tests/services/test_timezone_resolution.py`. |
| verification-gap / blind-hunter | `execute_search_ledger` `categories`, `tx_type`, and `include_scheduled_bills` modes unverified | medium | patch | Pre-verified by verification-gap; added unit tests in `tests/unit/test_search_ledger_tool.py`. |
| blind-hunter | `tx_type="all"` sums positive income and expense amounts without netting | low | defer | Verified in `tools.py:466-469`; deferred as outside Story 27.2's `tx_type="expense"` primary scope. |
| blind-hunter / edge-case-hunter | `scope="personal"` runs after `MAX_DECRYPTED_RECORDS` truncation and omits `records_truncated` flag | low | defer | Verified in `tools.py:305-333`; deferred for >2000-record households. |
| blind-hunter | Raw decrypted `concept` strings returned to LLM without `_sanitize_concept_for_prompt` | low | defer | Verified in `tools.py:263-272,499`; deferred to prompt-injection hardening follow-up. |
| blind-hunter | `include_scheduled_bills="auto"` misses future bills in `"this_month"`/`"this_year"` due to `future_inclusive=False` | false | — | Intentional default for historical spending queries (`"cuanto pague"`). |
| blind-hunter | `ModelRetry` payload omits `ambiguous_distinct_concepts` | low | — | `distinct_concepts_in_window` already provides the full vocabulary superset. |
| blind-hunter | Stemming before accent folding causes `"Cafetería"` vs `"cafeteria"` mismatch | false | — | Explicitly required by AC 27.2.3 & `test_normalization_order_stemming_before_accent_folding`. |
| blind-hunter | Duplicate schema between `QueryLedgerParams` and `CLANOMY_TOOLS_DECLARATIONS` | low | — | Matches pre-existing pattern for all 4 other tools in `tools.py`. |
| edge-case-hunter | `execute_search_ledger` lacks `retries=2` counter | false | — | `retries=2` is enforced by PydanticAI `Agent(..., retries=2)` in Story 27.3. |
