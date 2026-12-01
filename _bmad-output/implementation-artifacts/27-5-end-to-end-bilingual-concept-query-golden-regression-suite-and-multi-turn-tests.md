---
story_id: "27.5"
epic_id: "27"
title: "End-to-End Bilingual Concept-Query Golden Regression Suite & Multi-Turn Tests"
status: "ready-for-dev"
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
- [ ] **AC 27.5.1 (Exact Production Reproduction E2E Test):** Add an end-to-end integration test in `tests/integration/test_conversational_ledger_e2e.py` seeding encrypted `Transaction` rows (3 monthly `"Cuota auto"` expenses, `"Cuota gimnasio"`, `"Salary"` income, `"Exchange"` USD swap) and a pending `"Cuota auto"` `ScheduledBill` (`$716,946.16 ARS`, due `10/12`), asserting through `AIOrchestrator.simulate_message(..., dry_run=False)`:
  1. Logging `"Cuota auto $716946,16 10/12"` returns a **Spanish** scheduled bill confirmation.
  2. Asking `"Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"` routes through `AgentService` -> `search_ledger` and returns the exact 3-month `"Cuota auto"` subtotal (excluding `Salary`, `Exchange`, `"Cuota gimnasio"`, and future unpaid bills).
  3. Asking follow-up `"¿Y cuánto me queda pendiente este mes?"` within 15 minutes resolves the pending `$716,946.16 ARS` bill using persisted session context.
- [ ] **AC 27.5.2 (Two-Step Alias Self-Correction & Settled-Bill Deduplication E2E):** Verify via `FunctionModel` that querying `"car installments last 3 months"` against encrypted `"Plan Rombo"` rows triggers `ModelRetry` -> `exact_concepts=["Plan Rombo"]` -> exact `Decimal` total, and that a paid `ScheduledBill` linked via `paid_transaction_id` is counted once.
- [ ] **AC 27.5.3 (Cross-Instance Persistence & 15-Min TTL Decay):** Verify that re-instantiating `AIOrchestrator()` / `AgentService()` preserves multi-turn context via `HybridAgentSessionStore` (`agent_session` table) when `<900s` elapsed, and flushes stale history when `>900s` elapsed.
- [ ] **AC 27.5.4 (Full Build & Regression Gate):** Run the full repository test suite (`pytest`) confirming 100% pass rate and ≥85% coverage with zero regressions across existing Epic 1–26 tests.
