---
id: SPEC-conversational-ledger-orchestration
companions:
  - ledger-query-dsl.md
  - architecture-diagrams.md
  - ../../planning-artifacts/research/technical-conversational-ledger-orchestration-2026-12-01/research.md
sources: []
---

> **Canonical contract.** This SPEC and the files in `companions:` are the complete, preservation-validated contract for what to build, test, and validate. Source documents listed in frontmatter are for traceability — consult them only if you need narrative rationale or prose color this contract intentionally omits.

# Conversational Ledger Orchestration & Encrypted Query Architecture

## Why

**A pain to solve and an architectural defect to close:** Clanomy household members asking item-specific historical questions in natural language (such as *"Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"* right after scheduling *"Cuota auto $716946,16 10/12"*) receive unfiltered 90-day macro category dumps contaminated by salaries and FX exchanges, while scheduled bill confirmations misdetect Spanish inputs as English. Live traffic in `AIOrchestrator` bypasses `AgentService` onto a stateless waterfall whose post-hoc grand-total parity gate overwrites valid sub-category answers, and `AgentService` itself contains four latent defects (ephemeral per-call session instantiation, non-optional `family_id` validation crashes, hardcoded single-provider coupling, and macro-only tools lacking concept search). Closing this gap turns Clanomy into a trustworthy, bilingual conversational financial assistant without compromising zero-knowledge encryption.

## Capabilities

- **CAP-1**
  - **intent:** Household members can ask historical or projected questions filtered by specific item concepts, merchants, categories, or arbitrary date ranges in Spanish or English—even when descriptions contain plurals, accents, typos, cross-lingual terms, or opaque brand names (e.g., *"Plan Rombo"* for car installments).
  - **success:** Asking *"¿Cuánto pagué de cuotas de autos los últimos 3 meses?"* over a ledger containing *"Cuota auto"*, *"Plan Rombo"*, unrelated *"Cuota gimnasio"*, salaries, and FX swaps returns the exact currency-segregated sum and itemized/monthly breakdown of matching car-installment records only.
- **CAP-2**
  - **intent:** The system unifies historical transactions and scheduled bills across past, present, and future windows without double-counting settled bills or mixing incomes and currency exchanges into expense queries.
  - **success:** Settling a `ScheduledBill` (`status='paid'`, linked via `paid_transaction_id`) and querying historical obligations counts that payment exactly once, and default expense queries exclude `income` and FX `Exchange` legs from expense totals.
- **CAP-3**
  - **intent:** Users can ask multi-turn follow-up questions that resolve prior time windows, concepts, and currencies across server restarts while automatically expiring idle conversation state after 15 minutes.
  - **success:** A follow-up question sent within 15 minutes (even across a process restart or separate worker) resolves prior turn context without re-stating filters, whereas a message sent after `>900` seconds of inactivity starts with a clean context window.
- **CAP-4**
  - **intent:** The conversational agent executes multi-step tool calling seamlessly across configured cloud and local LLM providers (`gemini`, `groq`, `openai`, `ollama`) with automatic failover when an upstream provider rate-limits, errors, or malforms a tool call.
  - **success:** Multi-turn tool loops succeed on Gemini 2.5+ thinking models without `thought_signature` errors, translate strict schemas on OpenAI, and automatically fail over to a secondary configured provider when Groq returns HTTP `400 tool_use_failed` or HTTP `429`/`5xx`.
- **CAP-5**
  - **intent:** Natural-language financial queries route primarily through the stateful tool-calling agent, falling back to a deterministic summary circuit breaker only when all configured LLM providers fail or exhaust iteration budgets.
  - **success:** Live `action="query"` and zero-amount non-payment inquiries invoke `AgentService.run()` as primary handler, and simulated total LLM failure returns a clean, expense-filtered deterministic fallback without stack traces or unfiltered parity-gate overwrites.
- **CAP-6**
  - **intent:** Bilingual Spanish and English obligation logs and natural-language questions are detected accurately at webhook ingress and template rendering.
  - **success:** Logging *"Cuota auto $716946,16 10/12"* renders the scheduled bill confirmation in Spanish, and Spanish inquiries beginning with *"me podes decir"*, *"cuanto"*, *"cuánto"*, or *"pague"* classify accurately without misrouting as zero-amount bill settlements.

## Constraints

- **Zero-Knowledge Ciphertext Preservation:** `Transaction.concept`, `Transaction.amount`, `ScheduledBill.concept`, and `ScheduledBill.amount` must remain randomized-IV Fernet ciphertexts at rest in PostgreSQL; storing plaintext concepts/amounts or deterministic HMAC blind indexes in PostgreSQL is forbidden.
- **Zero LLM Arithmetic:** All sums, subtotals, counts, and monthly breakdowns must be computed in Python using `Decimal` arithmetic inside backend tools before synthesis; LLMs must never sum financial figures in tokens.
- **Atomic Turn-Boundary & `thought_signature` Integrity:** Persisted session histories and sliding-window trimmers (retaining at most 3 complete user/assistant turns) must preserve provider-specific part metadata (`thought_signature`) and slice strictly at outer user-request boundaries so `ToolCallPart` and `ToolReturnPart` pairs are never orphaned.
- **Framework-Agnostic `AgentService.run()` Seam:** `pydantic-ai-slim` orchestration must remain encapsulated behind `AgentService.run()`, accepting `family_id: Optional[UUID] = None` safely for solo or dry-run callers.
- **Read-Only Tenant-Bound Query Isolation:** Query-mode agent executions expose strictly read-only tools with `family_id` and `user_id` bound server-side in `AgentContext` (never passed as LLM-controlled tool arguments) and enforce PostgreSQL Row-Level Security on the session table.
- **Container TLS & Slim Package Hygiene:** Container builds must include OS `ca-certificates` for `httpx2` TLS verification and install `pydantic-ai-slim` extras without co-installing the monolithic `pydantic-ai` package.

## Non-goals

- Generating or executing raw LLM Text-to-SQL queries against PostgreSQL.
- Adding deterministic searchable encryption columns, HMAC blind indexes, or `pgvector` embeddings on encrypted ledger fields.
- Adopting monolithic `langchain` or `langgraph-checkpoint-postgres` 4-table superstep checkpointing.
- Exposing mutating tools (logging, editing, deleting transactions, or settling bills) inside read-only query-agent turns; mutations remain governed by `AIOrchestrator` extraction and confirmation flows.

## Success signal

In Telegram or `/simulate/message`, a Spanish-speaking household logs `"Cuota auto $716946,16 10/12"` (receiving a Spanish scheduled-bill confirmation), immediately asks `"Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"` (receiving the exact `Decimal`-verified sum of historical car-installment payments over the prior 90 days—matching *"Cuota auto"* and any financier alias via two-step concept resolution, excluding salaries/exchanges, and deduplicating settled bills), and follows up with `"¿Y cuánto me queda pendiente este mes?"` (receiving the pending `$716,946.16 ARS` obligation via persisted session context).

## Assumptions

- Existing PostgreSQL deployments (Render / Supabase) support `JSONB` storage and Row-Level Security policies for the new `agent_session` table introduced in Alembic migration `0014_add_agent_session_table.py`.
- A per-query in-memory decryption cap (`MAX_DECRYPTED_RECORDS`, default `2,000` rows within the SQL-filtered date window) covers 99%+ of household historical queries while bounding worst-case latency below `100 ms`.
