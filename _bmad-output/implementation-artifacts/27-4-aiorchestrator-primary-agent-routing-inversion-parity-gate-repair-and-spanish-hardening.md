---
story_id: "27.4"
epic_id: "27"
title: "AIOrchestrator Primary Agent Routing Inversion, Parity-Gate Repair & Spanish Hardening"
status: "ready-for-dev"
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
- [ ] **AC 27.4.1 (Primary `AgentService` Routing in `AIOrchestrator`):** In `src/services/ai_orchestrator.py` (both `unified.action == "query"` at `#L826` and zero-amount non-payment inquiries at `#L1065`), when `settings.ENABLE_AGENTIC_CORE` is `True`, invoke `_run_agentic_query()` **first** (passing resolved `active_tz`, `user_name`, `family_currency`, `is_spanish`, and reusing the singleton session store), appending `_get_overdue_bills_reminder` on general status queries as before, and falling back to `DecoupledQueryPipeline` / `QueryService` only on unhandled exception.
- [ ] **AC 27.4.2 (Spanish Language & Pre-Flight Query Detection):** Expand `is_spanish_text()` in `src/templates/common.py` with financial obligation/inquiry markers (`"cuota"`, `"cuotas"`, `"auto"`, `"autos"`, `"vto"`, `"vencimiento"`, `"seguro"`, `"patente"`, `"alquiler"`, `"expensas"`, `"cuanto"`, `"cuánto"`, `"pague"`, `"pagué"`, `"me podes"`, `"podés"`, `"decime"`, `"ultimos"`, `"últimos"`), and add Spanish inquiry prefixes to `_is_query_or_command()` in `src/api/routes/telegram.py`.
- [ ] **AC 27.4.3 (Regex Fallback Disambiguation for Past-Tense Cost Questions):** Update `fallback_regex_classify()` in `src/services/extraction/fallback.py` so explicit interrogative phrases (`"cuanto pague"`, `"cuánto pagué"`, `"me podes decir cuanto"`, `"how much did i pay"`) classify as `action="query"` instead of falling through to zero-amount `log_transaction` bill settlement claims.
- [ ] **AC 27.4.4 (Circuit-Breaker `DecoupledQueryPipeline` Repairs):** In `src/services/query/dataset_router.py`, enforce `tx_type="expense"` on the default `"expenses"` route (and normalize `category_hints` via `resolve_category_alias`), deduplicate paid `ScheduledBill` rows via `paid_transaction_id`, and in `src/services/query/synthesizer.py`, bypass unfiltered grand-total rejection in `verify_response_parity()` whenever `ast.entities.concept_hints` is non-empty.
- [ ] **AC 27.4.5 (Targeted Unit Tests):** Add tests verifying Spanish rendering of `"Cuota auto $716946,16 10/12"`, regex fallback `action="query"` on `"Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"`, and primary `AgentService` invocation in `AIOrchestrator`.
