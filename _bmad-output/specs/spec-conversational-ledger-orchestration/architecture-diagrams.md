# Companion Contract: Architecture Spine, Decisions & Diagrams

## 1. Architectural Paradigm & Invariants (`AD-1` – `AD-6`)

**Paradigm:** **Tool-Grounded Typed Agent Loop over Zero-Knowledge Metadata-Narrowed Ledger** — thin single-agent orchestration (`pydantic-ai-slim`) delegating all decryption, fuzzy/morphological matching, and `Decimal` math to deterministic domain tools behind a stable service facade.

- **AD-1 (`[ADOPTED]` — Primary Agentic Query Routing & Reversibility Seam)**
  - **Binds:** `src/services/ai_orchestrator.py` and `src/services/agent/service.py`.
  - **Prevents:** Stateless pipeline hijacking, unreachable dead-code agent paths, and vendor/framework lock-in across orchestrator callers.
  - **Rule:** `AIOrchestrator._orchestrate_impl()` MUST invoke `AgentService.run()` as the primary handler for `unified.action == "query"` (and zero-amount non-payment inquiries) when `ENABLE_AGENTIC_CORE=True`, keeping `AgentService.run()`'s Python signature framework-agnostic and reserving deterministic pipeline synthesis strictly for the Fallback Circuit Breaker.

- **AD-2 (`[ADOPTED]` — Multi-Provider `FallbackModel` & Native Protocol Fidelity)**
  - **Binds:** `src/services/agent/service.py` and `requirements.in`.
  - **Prevents:** Gemini 2.5/3 `thought_signature` stripping, OpenAI `strict` schema rejections, Groq `400 tool_use_failed` crashes, and single-provider hardcoding.
  - **Rule:** `AgentService` MUST resolve models dynamically from `settings` using `pydantic-ai-slim[google,openai,groq]` native adapters (`GoogleModel`, `GroqModel`, `OpenAIChatModel`, `OllamaModel`) chained via `FallbackModel` (defaulting to failover on `ModelAPIError` / `ModelHTTPError` 4xx/5xx), with `temperature=0.1` and `parallel_tool_calls=False` when routing to Groq.

- **AD-3 (`[ADOPTED]` — Hybrid Two-Tier Session Store with Atomic Turn-Boundary Trimming)**
  - **Binds:** `src/db/models.py`, `alembic/versions/0014_add_agent_session_table.py`, and `src/services/agent/session_store.py`.
  - **Prevents:** Per-request session garbage collection, multi-worker/restart amnesia, >15-minute context contamination, and `400` errors from orphaned `ToolReturnPart` messages.
  - **Rule:** Persist `ModelMessagesTypeAdapter` JSON payloads in a single PostgreSQL table (`agent_session` with RLS enabled, keyed by `(family_id, user_id)` and `updated_at` 900s TTL) fronted by a module-singleton LRU cache (`max_sessions=1000`), and slice prompt history via `ProcessHistory` strictly on outer user-request boundaries (`max_user_turns=3`).

- **AD-4 (`[ADOPTED]` — Two-Step Encrypted Ledger Query DSL & Zero Post-Hoc Total Overwrites)**
  - **Binds:** `src/services/agent/tools.py`, `src/services/query/concept_matcher.py`, and `src/services/query/synthesizer.py`.
  - **Prevents:** Raw SQL generation over Fernet ciphertexts, Spanish plural/brand-alias search misses, settled-bill double counting, income/exchange contamination, and false rejections of filtered answers by unfiltered grand-total parity gates.
  - **Rule:** Item/concept and custom-window queries MUST execute via `search_ledger` (SQL metadata pushdown -> Python Fernet decrypt -> `paid_transaction_id` deduplication -> Snowball stem + `RapidFuzz` match -> `ModelRetry` distinct-concept self-correction -> Python `Decimal` aggregation). `QuerySynthesizer.verify_response_parity()` MUST NOT reject responses when `concept_hints` or sub-filters are active.

- **AD-5 (`[ADOPTED]` — Read-Only Server-Bound Query Context)**
  - **Binds:** `src/services/agent/tools.py`.
  - **Prevents:** Cross-tenant leakage and indirect prompt-injection privilege escalation from decrypted transaction descriptions.
  - **Rule:** Query-agent tools MUST be strictly read-only and read `family_id: Optional[UUID]` (`effective_family_id = family_id or user_id`) and `user_id: UUID` exclusively from server-constructed `AgentContext`.

- **AD-6 (`[ADOPTED]` — Container TLS & Slim Package Isolation)**
  - **Binds:** `Dockerfile` / `Containerfile` and `requirements.in`.
  - **Prevents:** `httpx2` OS trust-store TLS handshake failures in minimal Podman/Docker images and `pydantic_ai` namespace collisions.
  - **Rule:** Pin `pydantic-ai-slim[google,openai,groq]`, `rapidfuzz`, and `snowballstemmer` in `requirements.in` (never co-installing monolithic `pydantic-ai`) and ensure `ca-certificates` is installed in the runtime container image.

---

## 2. End-to-End Conversational Query Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    actor User as Telegram User
    participant Orch as AIOrchestrator
    participant Agent as AgentService (PydanticAI + FallbackModel)
    participant Store as HybridSessionStore (LRU + Postgres JSONB)
    participant Tool as search_ledger (Encrypted DSL)
    participant DB as PostgreSQL (Fernet Ciphertexts)
    participant CB as CircuitBreaker (Repaired Fallback)

    User->>Orch: "Me podes decir cuanto pague de cuotas de autos los ultimos 3 meses?"
    Orch->>Orch: Classify action="query" + detect Spanish markers
    Orch->>Agent: run(text, user_id, family_id, tz, currency, is_spanish=True)
    Agent->>Store: get_history(user_id, family_id) [TTL <= 900s]
    Store-->>Agent: Atomic list[ModelMessage] (<= 3 user turns, thought_signature intact)

    Agent->>Tool: search_ledger(timeframe="last_90_days", tx_type="expense", search_terms=["cuota auto", "prendario", "auto"])
    Tool->>DB: SELECT Transaction (type='expense') + ScheduledBill WHERE family_id & date range
    DB-->>Tool: Encrypted rows (~370 rows)
    Tool->>Tool: Fernet decrypt + dedupe paid_transaction_id + exclude Exchange + Snowball/RapidFuzz

    alt Confident lexical match (score >= 82, e.g. "Cuota auto")
        Tool-->>Agent: LedgerQueryEnvelope (Decimal totals_by_currency, monthly breakdown, <=10 exemplars)
    else 0 lexical matches (e.g. stored as "Plan Rombo")
        Tool-->>Agent: ModelRetry(distinct_concepts_in_window=["Plan Rombo (3)", "Luz (3)", ...])
        Agent->>Tool: search_ledger(timeframe="last_90_days", exact_concepts=["Plan Rombo"])
        Tool-->>Agent: LedgerQueryEnvelope (Decimal totals_by_currency, monthly breakdown)
    end

    alt Primary/Fallback LLM succeeds
        Agent->>Store: save_turn(all_messages) [1 JSONB upsert + LRU update]
        Agent-->>Orch: Grounded Spanish conversational breakdown
    else All providers fail (FallbackExceptionGroup / timeout)
        Agent->>CB: Execute repaired deterministic query summary (tx_type='expense')
        CB-->>Agent: Deterministic verified response
        Agent-->>Orch: Fallback response
    end
    Orch-->>User: Exact car-installment 3-month total & breakdown
```

---

## 3. Component & Data Ownership Diagram

```mermaid
flowchart TD
    TG["Telegram Webhook / Simulate API"] --> ORCH["AIOrchestrator (src/services/ai_orchestrator.py)"]
    ORCH -->|"Fast-path commands (/month, /bills)"| FP["Zero-Token SQL/Python Handlers"]
    ORCH -->|"action == log / edit / undo"| MUT["Transaction & Bill Mutation Handlers"]
    ORCH -->|"action == query (Primary)"| AS["AgentService Facade (src/services/agent/service.py)"]

    subgraph PAI["PydanticAI Runtime (pydantic-ai-slim)"]
        FM["FallbackModel (Gemini -> Groq / OpenAI / Ollama)"]
        PH["ProcessHistory (Atomic 3-Turn Boundary Trimmer)"]
        TOOLS["Read-Only Domain Tools (tools.py)"]
    end

    AS --> FM
    AS --> PH
    FM --> TOOLS
    AS <-->|"ModelMessagesTypeAdapter JSON"| SS["HybridAgentSessionStore (LRU + agent_session JSONB, 15m TTL)"]

    TOOLS -->|"Item / Concept / Custom Window"| SL["search_ledger DSL + ConceptMatcher (RapidFuzz + Snowball)"]
    TOOLS -->|"Macro Fast Tools"| MT["query_savings / query_cash_flow / query_bills / query_history"]

    SL --> DB[("PostgreSQL: transaction & scheduled_bill (Fernet Encrypted)")]
    MT --> DB
    SS --> DB
    AS -.->|"On total provider outage"| DQP["Repaired Deterministic Fallback"]
```
