---
story_id: "27.4"
epic_id: "27"
title: "AIOrchestrator Primary Agent Routing Inversion, Parity-Gate Repair & Spanish Hardening"
status: "done"
baseline_commit: "2d9d78a7797b8abfb7f6d4eb731451ac7d4d6270"
priority: "high"
author: "Amelia, Sally, Dr. Quinn & John"
date: "2026-12-01"
spec_ref: "_bmad-output/specs/spec-conversational-ledger-orchestration/SPEC.md"
---

# Story 27.4: `AIOrchestrator` Primary Agent Routing Inversion, Legacy Fallback Parity-Gate Repair & Spanish Hardening

## 1. Overview & Context

Even with `AgentService` upgraded, live Telegram queries will never reach it until `AIOrchestrator._orchestrate_impl()` (`src/services/ai_orchestrator.py#L826-L880` and `#L1065-L1106`) is inverted to call `AgentService` **first** rather than burying it inside `DecoupledQueryPipeline`'s `except` block.

Simultaneously, three adjacent defects surfaced in Tony's live Telegram trace:
1. Logging `"Cuota auto $716946,16 10/12"` rendered `📋 1 Scheduled Bill(s):` in English because `"cuota"`, `"auto"`, and `"vto"` were missing from `spanish_markers` in `src/templates/common.py#L77-L95`.
2. `_is_query_or_command()` in `src/api/routes/telegram.py#L155-L171` only checked English question prefixes, and `fallback_regex_classify()` in `src/services/extraction/fallback.py#L164` blocked `"cuanto"` queries from classifying as `action="query"` whenever past-tense `"pague"` appeared.
3. In the circuit-breaker `DecoupledQueryPipeline`, `DatasetRouter` (`src/services/query/dataset_router.py#L165-L171`) omitted `tx_type="expense"` on default expense queries, and `QuerySynthesizer.verify_response_parity()` (`src/services/query/synthesizer.py#L187-L230`) falsely rejected concept-filtered answers whenever the unfiltered grand total was absent.

---

## 2. User Story & Acceptance Criteria

### User Story
As a Spanish or English Telegram User,  
I want my natural-language questions routed directly to the intelligent ledger agent and my Spanish scheduled bills confirmed in Spanish,  
So that logging `"Cuota auto $716946,16 10/12"` and asking `"Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"` work naturally end-to-end.

### Acceptance Criteria
- [x] **AC 27.4.1 (Primary `AgentService` Routing in `AIOrchestrator`):** In `src/services/ai_orchestrator.py` (both `unified.action == "query"` at `#L826` and zero-amount non-payment inquiries at `#L1065`), when `settings.ENABLE_AGENTIC_CORE` is `True`, invoke `_run_agentic_query()` **first** (passing resolved `active_tz`, `user_name`, `family_currency`, `is_spanish`, and reusing the singleton session store), appending `_get_overdue_bills_reminder` on general status queries as before, and falling back to `DecoupledQueryPipeline` / `QueryService` only on unhandled exception.
- [x] **AC 27.4.2 (Spanish Language & Pre-Flight Query Detection):** Expand `is_spanish_text()` in `src/templates/common.py` with financial obligation/inquiry markers (`"cuota"`, `"cuotas"`, `"auto"`, `"autos"`, `"vto"`, `"vencimiento"`, `"seguro"`, `"patente"`, `"alquiler"`, `"expensas"`, `"cuanto"`, `"cuánto"`, `"pague"`, `"pagué"`, `"me podes"`, `"podés"`, `"decime"`, `"ultimos"`, `"últimos"`), and add Spanish inquiry prefixes to `_is_query_or_command()` in `src/api/routes/telegram.py`.
- [x] **AC 27.4.3 (Regex Fallback Disambiguation for Past-Tense Cost Questions):** Update `fallback_regex_classify()` in `src/services/extraction/fallback.py` so explicit interrogative phrases (`"cuanto pague"`, `"cuánto pagué"`, `"me podes decir cuanto"`, `"how much did i pay"`) classify as `action="query"` instead of falling through to zero-amount `log_transaction` bill settlement claims.
- [x] **AC 27.4.4 (Circuit-Breaker `DecoupledQueryPipeline` Repairs):** In `src/services/query/dataset_router.py`, enforce `tx_type="expense"` on the default `"expenses"` route (and normalize `category_hints` via `resolve_category_alias`), deduplicate paid `ScheduledBill` rows via `paid_transaction_id`, and in `src/services/query/synthesizer.py`, bypass unfiltered grand-total rejection in `verify_response_parity()` whenever `ast.entities.concept_hints` is non-empty.
- [x] **AC 27.4.5 (Targeted Unit Tests):** Add tests verifying Spanish rendering of `"Cuota auto $716946,16 10/12"`, regex fallback `action="query"` on `"Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"`, and primary `AgentService` invocation in `AIOrchestrator`.


## Review Triage Log

| Layer | Finding | Verdict | Route | Evidence |
|---|---|---|---|---|
| blind-hunter / edge-case-hunter | Empty/whitespace `AgentService` response skips `DecoupledQueryPipeline` fallback in `_route_query_with_fallback` | medium | patch | Verified in `ai_orchestrator.py:581-593`; normalized blank `response_text` to `None`. |
| edge-case-hunter | `_get_overdue_bills_reminder` outside `try/except` in `_route_query_with_fallback` | low | patch | Verified in `ai_orchestrator.py:614-619`; wrapped in `try/except` with warning log. |
| blind-hunter | `is_payment_claim` hijacks zero-amount interrogatives (`"cuanto pague..."`) | medium | patch | Verified in `ai_orchestrator.py:1100`; excluded `?` and `cuanto`/`cuánto`/`how much`. |
| edge-case-hunter / blind-hunter | `verify_response_parity` allows whitespace-only response and `[""]` in `concept_hints` | low | patch | Verified in `synthesizer.py:197-206`; checked `.strip()` and filtered truthy `concept_hints`. |
| blind-hunter / edge-case-hunter | Substring `"auto"`/`"autos"` in `is_spanish_text` and `"que"`/`"como"` prefix in `_is_query_or_command` false-trigger on English/non-queries | medium | patch | Verified in `common.py:86-97` & `telegram.py:165-171`; switched to word-boundary regexes. |
| blind-hunter / edge-case-hunter | `fallback_regex_classify` interrogative regex misses `"puedes"` and plural `"pagamos"`/`"gastamos"` | medium | patch | Verified in `fallback.py:165-169`; expanded regex. |
| verification-gap / blind-hunter | Missing tests for `AgentService -> DecoupledQueryPipeline` fallback, `reject_log_expense=True`, and `QuerySynthesizer.synthesize(..., ast=ast)` | medium | patch | Pre-verified by verification-gap; added unit tests in `test_orchestrator_agentic.py` and `test_decoupled_pipeline_and_synthesizer.py`. |
| blind-hunter | `resolve_category_alias("other")` returns `"Other Income"` on expense-only route in `DatasetRouter` | low | defer | Verified in `dataset_router.py:355`; pre-existing `resolve_category_alias` behavior deferred to `deferred-work.md`. |
| blind-hunter | `DatasetRouter` only reads `category_hints[0]` / `concept_hints[0]` and omits `concept_hints` on `bills` | low | defer | Verified in `dataset_router.py:164-175`; deferred to `deferred-work.md`. |
| blind-hunter | Duplicated `_get_user_info` lookup & `overdue_block` on legacy `QueryService` fallback | low | — | Legacy `QueryService` formats its own responses. |
