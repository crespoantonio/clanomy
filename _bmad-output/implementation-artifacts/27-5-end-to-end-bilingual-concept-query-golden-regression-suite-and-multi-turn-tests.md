---
story_id: "27.5"
epic_id: "27"
title: "End-to-End Bilingual Concept-Query Golden Regression Suite & Multi-Turn Tests"
status: "done"
baseline_commit: "e53add361cd64d733f1097c747f14889b2181ef2"
priority: "high"
author: "Murat, Amelia & Winston"
date: "2026-12-01"
spec_ref: "_bmad-output/specs/spec-conversational-ledger-orchestration/SPEC.md"
---

# Story 27.5: End-to-End Bilingual Concept-Query Golden Regression Suite & Multi-Turn Tests

## 1. Overview & Context

In Epic 26, 728 unit tests passed while `AgentService` remained unreachable in live `AIOrchestrator` execution because unit tests exercised `AgentService.run()` in isolation while orchestrator tests exercised `DecoupledQueryPipeline`.

This story closes that integration testing blind spot with deterministic end-to-end tests through `AIOrchestrator.simulate_message()` backed by encrypted SQLite/SQLModel fixtures and PydanticAI `FunctionModel` harnesses—verifying the exact user scenario that triggered Epic 27 alongside multi-turn session durability and provider failover.

---

## 2. User Story & Acceptance Criteria

### User Story
As a Master Test Architect and Developer,  
I want deterministic integration and regression tests covering `AIOrchestrator` -> `AgentService` -> `search_ledger` across Spanish/English concept queries, settled-bill deduplication, two-step alias resolution, and restart-persistent 15-minute session memory,  
So that dead-path wiring regressions and math contamination can never slip past CI again.

### Acceptance Criteria
- [x] **AC 27.5.1 (Exact Production Reproduction E2E Test):** Add an end-to-end integration test in `tests/integration/test_conversational_ledger_e2e.py` seeding encrypted `Transaction` rows (3 monthly `"Cuota auto"` expenses, `"Cuota gimnasio"`, `"Salary"` income, `"Exchange"` USD swap) and a pending `"Cuota auto"` `ScheduledBill` (`$716,946.16 ARS`, due `10/12`), asserting through `AIOrchestrator.simulate_message(..., dry_run=False)`:
  1. Logging `"Cuota auto $716946,16 10/12"` returns a **Spanish** scheduled bill confirmation.
  2. Asking `"Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"` routes through `AgentService` -> `search_ledger` and returns the exact 3-month `"Cuota auto"` subtotal (excluding `Salary`, `Exchange`, `"Cuota gimnasio"`, and future unpaid bills).
  3. Asking follow-up `"¿Y cuánto me queda pendiente este mes?"` within 15 minutes resolves the pending `$716,946.16 ARS` bill using persisted session context.
- [x] **AC 27.5.2 (Two-Step Alias Self-Correction & Settled-Bill Deduplication E2E):** Verify via `FunctionModel` that querying `"car installments last 3 months"` against encrypted `"Plan Rombo"` rows triggers `ModelRetry` -> `exact_concepts=["Plan Rombo"]` -> exact `Decimal` total, and that a paid `ScheduledBill` linked via `paid_transaction_id` is counted once.
- [x] **AC 27.5.3 (Cross-Instance Persistence & 15-Min TTL Decay):** Verify that re-instantiating `AIOrchestrator()` / `AgentService()` preserves multi-turn context via `HybridAgentSessionStore` (`agent_session` table) when `<900s` elapsed, and flushes stale history when `>900s` elapsed.
- [x] **AC 27.5.4 (Full Build & Regression Gate):** Run the full repository test suite (`pytest`) confirming 100% pass rate and ≥85% coverage with zero regressions across existing Epic 1–26 tests.


## Review Triage Log

| Layer | Finding | Verdict | Route | Evidence |
|---|---|---|---|---|
| edge-case-hunter / blind-hunter | Steps 2–3 of `test_ac_27_5_1` and `test_ac_27_5_3` omit `extraction_service`, risking live LLM calls or slow network timeouts | medium | patch | Verified in `test_conversational_ledger_e2e.py:375-394,601-643`; patched to pass `_make_fallback_extraction_service()` wrapping `fallback_regex_classify`. |
| edge-case-hunter / blind-hunter | `due_in_current_month` in `test_ac_27_5_1` is calendar/UTC-boundary sensitive | medium | patch | Verified in `test_conversational_ledger_e2e.py:333`; patched to use `ZoneInfo("America/Argentina/Buenos_Aires")` and `calendar.monthrange`. |
| blind-hunter | `e2e_ledger_db` does not dispose `test_engine` and omits `command_handler`/`notion_handler` engine patches | low | patch | Verified in `test_conversational_ledger_e2e.py:38-97`; converted to `yield` with `test_engine.dispose()` and added handler engine patches. |
| blind-hunter | `assert` statements inside `FunctionModel` callbacks can be masked by Fallback Circuit Breaker | medium | patch | Verified in `test_conversational_ledger_e2e.py:267-303,494-516`; captured payloads and moved assertions into test bodies. |
| blind-hunter | Step 1 of `test_ac_27_5_1` mocks `mock_bill_extractor` for `"Cuota auto $716946,16 10/12"` | false | — | Regex fallback intentionally does not parse bare `10/12` without a due keyword; comma-decimal parsing is tested in `test_fallback_decimals.py`. |
| blind-hunter | `test_ac_27_5_3` uses plain `TextPart` replies without tool calls | low | — | Multi-part `ToolCallPart`/`ToolReturnPart` + `ThinkingPart` persistence is covered in `test_agent_service_pydanticai.py`. |
| blind-hunter | `test_ac_27_5_2` has no companion unlinked-bill case | low | — | Unlinked pending vs settled paid bills are covered in `test_search_ledger_tool.py`. |
