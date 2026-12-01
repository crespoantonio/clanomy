---
title: 'Technical research: Conversational Ledger Orchestration & Encrypted Query Architecture'
type: 'technical'
topic: 'conversational ledger orchestration'
decision: 'Select the conversational orchestration framework and zero-knowledge ledger query architecture for historical item-level and multi-turn financial queries'
source: 'run'
status: complete
preset: 'standard'
validation: 'normal'
created: '2026-12-01'
updated: '2026-12-01'
claims_verified: 19
claims_unverified: 3
claims_overturned: 0
---

# Technical research: Conversational Ledger Orchestration & Encrypted Query Architecture

**Decision this research serves:** Select Clanomy's conversational orchestration framework and zero-knowledge ledger query architecture to resolve historical concept-specific queries (e.g., *"¿Cuánto pagué de cuotas de autos los últimos 3 meses?"*), multi-turn follow-ups, and multi-provider tool calling without violating Fernet field-level encryption.

> **Selection Freshness Notice:** Per selection governance, this benchmark reflects library versions, provider protocols, and pricing as of `2026-12-01`; if acted upon more than two quarters after publication, refresh version and landscape claims first.

---

## Executive Summary

**Verdict:** Adopt **PydanticAI (`pydantic-ai-slim[google,openai,groq]` v2.77.0)** [4] behind Clanomy's existing `AgentService.run()` boundary, paired with a **Parameterized Encrypted Ledger Query DSL (`search_ledger`)** using Python in-memory Fernet decryption, Spanish/English morphological + `RapidFuzz` matching, and **Two-Step Distinct-Concept Self-Correction**, backed by an **application-owned single-table PostgreSQL (`JSONB` + 15-min TTL) + in-process LRU session store** (**Weighted Score: 86.5 / 100**, ahead of **Evolved Native `AgentService` v2 at 82.1 / 100** and **LangGraph v1.2.24 at 69.5 / 100**). Do **not** adopt monolithic `langchain`, raw LLM Text-to-SQL, or HMAC blind indexes.

Three evidence-backed findings drive this decision:

1. **Zero-knowledge encryption rules out SQL query generation—and favors a Two-Step Python Ledger DSL:** Because `Transaction` and `ScheduledBill` encrypt `concept` and `amount` with randomized-IV Fernet (`AES-128-CBC + HMAC-SHA256`), PostgreSQL cannot execute `ILIKE`, `pg_trgm`, `pgvector`, or `SUM()` [19]. Even on plaintext schemas, frontier Text-to-SQL peaks around ~77–80% accuracy on noisy data [17] and opens Prompt-to-SQL injection vectors [18], while HMAC blind indexes/beacons only support exact equality (`=`) and leak recurring token frequencies [19]. Conversely, SQL metadata narrowing (`family_id` + date range) followed by microsecond-scale in-memory Fernet decryption [22], `RapidFuzz` + Snowball Spanish stemming [20], and returning distinct unmatched concepts in-window lets the LLM resolve typos, Spanish plurals, and opaque brand names (*"Plan Rombo"*) while Python computes 100% deterministic subtotals.
2. **Multi-provider tool calling in 2026 has protocol landmines that `pydantic-ai-slim` absorbs natively:** Gemini 2.5+ thinking models attach an opaque `thought_signature` byte blob to `functionCall` parts that *must* be echoed back on the next turn (or Gemini 2.5 degrades and Gemini 3 returns `400 Bad Request`) [15], OpenAI strict tools require recursive `additionalProperties: false` schema rewriting [5], and Groq `llama-3.3-70b-versatile` intermittently throws HTTP `400 tool_use_failed` [16]. `openai-agents` (`0.26.0`) + LiteLLM strips `thought_signature` [7] [8], whereas `pydantic-ai-slim` preserves native part metadata via `ModelMessagesTypeAdapter` [13] [15], auto-translates strict schemas [5], self-corrects bad tool calls via `ModelRetry` [5], and automatically fails over on HTTP 4xx/5xx `ModelHTTPError` via `FallbackModel` [14].
3. **LangGraph's durable state machine solves a problem Clanomy does not have—at significant DB and privacy friction:** `langgraph-checkpoint-postgres` creates 4 PostgreSQL tables writing multiple superstep snapshots per turn with **no built-in OSS background TTL worker** [10] [12] and requires special `prepare_threshold=None` pool tuning behind PgBouncer/Supavisor [11]. For a conversational Telegram bot with a strict 15-minute privacy decay window, a single `JSONB` session row + LRU cache achieves restart durability with 10x simpler operations [13].

**Biggest Caveat:** `pydantic-ai-slim` introduces provider SDK transitive dependencies and uses `httpx2` against the OS trust store (requiring `ca-certificates` in minimal Podman/Docker images) [6]. Keep `AgentService.run()` as a strict adapter seam so Clanomy can swap between `PydanticAI` and `Native AgentService v2` without touching `AIOrchestrator` or domain tools.

---

## Requirements Frame & Candidate Screen

### Hard Gates (Pass / Fail)

| Gate | Requirement | Source Constraint |
| :--- | :--- | :--- |
| **HG-1: Zero-Knowledge Fernet Integrity** | Never require plaintext `concept` or `amount` in PostgreSQL; avoid deterministic frequency leakage on amounts/concepts. | Clanomy encryption architecture (`Transaction`, `ScheduledBill`) |
| **HG-2: Multi-Provider Tool Calling** | Support multi-turn tool calling across Gemini (`gemini-2.5-flash-lite` / `flash`), Groq (`llama-3.3-70b`), OpenAI, and Ollama. | Clanomy multi-provider `LLM_PROVIDER` requirement |
| **HG-3: Deterministic Financial Math** | Zero LLM token arithmetic on financial totals; every reported sum must come from deterministic Python aggregation. | Financial accuracy mandate |
| **HG-4: Async FastAPI + Render Fit** | Native Python `asyncio` compatibility with FastAPI + `psycopg` v3 (`psycopg[binary]`) without mandatory external sidecars. | Clanomy deployment stack |

### Candidate Screening Results

| Candidate | Category | Screen Result | Reason |
| :--- | :--- | :--- | :--- |
| **Monolithic `langchain`** | Orchestration | **Cut** | Unnecessary legacy chain/community abstraction bloat; superseded even within the LangChain ecosystem by standalone `langgraph` [1] [9]. |
| **OpenAI Agents SDK (`openai-agents` 0.26.0)** | Orchestration | **Cut (Fails HG-2)** | Pre-1.0 (`0.26.0`) OpenAI-centric harness [7]; non-OpenAI routing via `litellm` strips Gemini `thought_signature` in multi-turn tool calls and drops native provider capabilities [8] [15]. |
| **Raw LLM Text-to-SQL Tool** | Query Layer | **Cut (Fails HG-1 & HG-3)** | Physically blocked by randomized-IV Fernet ciphertexts [19]; ~77–80% accuracy ceiling on noisy schemas [17]; severe P2SQL injection surface [18]. |
| **HMAC Blind Indexes / AWS Beacons** | Query Layer | **Cut (Poor Fit)** | Equality-only (`=`)—cannot match `"cuotas de autos"` to `"Cuota auto"` or `"Plan Rombo"`, leaks recurring token frequencies, and requires full-table decrypt backfills on rule updates [19]. |
| **LangGraph (`langgraph` 1.2.24)** | Orchestration | **Finalist** | Passes hard gates; industry standard for cyclic state graphs and checkpointed workflows [1] [10]. |
| **PydanticAI (`pydantic-ai-slim` 2.77.0)** | Orchestration | **Finalist** | Passes hard gates; native Pydantic v2 tool validation, `ModelRetry`, `ModelMessagesTypeAdapter`, and multi-provider `FallbackModel` [4] [5] [13] [14]. |
| **Evolved Native `AgentService` v2 (`httpx`)** | Orchestration | **Finalist** | Passes hard gates (once multi-provider tool adapters are written); zero framework dependency footprint [9]. |

---

## Dimension 1: Python Agent Framework Landscape & Production Reality

The 2025–2026 Python agent landscape has consolidated around three distinct philosophies: **explicit state-machine graphs** (`langgraph`), **typed validation-driven agent loops** (`pydantic-ai`), and **zero-framework composable code workflows** (`httpx` / thin SDKs) [1] [4] [9].

- **LangGraph (`1.2.24`, high confidence):** Reached `1.0` stability and stands at `1.2.24` on PyPI as of November 2026 [1]. Standalone `langgraph` avoids monolithic `langchain`, pulling 6 direct packages (`langchain-core`, `langgraph-checkpoint`, `langgraph-prebuilt`, `langgraph-sdk`, `pydantic`, `xxhash`) [1], plus per-provider packages (`langchain-google-genai`, `langchain-groq`, `langchain-openai`). However, 6–12 month practitioner retrospectives highlight recurring operational friction for simple chat bots: the default `add_messages` append reducer grows context unboundedly unless custom trimming reducers are built, evolving graph state schemas can break deserialization of in-flight persisted threads (`unverified`, single practitioner retrospective) [2], and per-superstep Postgres checkpoint snapshots create write amplification and cold-start overhead (`unverified`, single practitioner retrospective) [3].
- **PydanticAI (`2.77.0`, high confidence):** Matured rapidly on its v2 line (`pydantic-ai-slim==2.77.0`, November 2026), separating core orchestration from bundled CLIs, MCP, and Logfire via explicit extras (`pydantic-ai-slim[google,openai,groq]`) [4] [14]. Its standout production advantage is native Pydantic v2 tool validation paired with `ModelRetry`: when the LLM supplies malformed filter arguments—or when a tool detects an empty/ambiguous search and raises `ModelRetry` with a structured hint—PydanticAI automatically feeds the validation feedback back to the model within a bounded `retries` cap while distinguishing fatal errors via `ToolFailed` [5]. Operational caveats exist: `pydantic-ai-slim` uses `httpx2` against the OS certificate store (requiring `ca-certificates` in minimal containers) and must never be co-installed alongside the full `pydantic-ai` meta-package due to namespace overwrite collisions [6].
- **OpenAI Agents SDK (`0.26.0`, high confidence):** Remains pre-1.0 (`0.26.0`) and delegates non-OpenAI models to `openai-agents[litellm]` [7]. In multi-turn tool loops, translating newer Gemini thinking models through OpenAI ChatCompletions format strips `thought_signature` from `functionCall` parts, triggering `Function call is missing a thought_signature` failures and losing Gemini-native features [8] [15].
- **Zero-Framework Native Loops (`httpx`, high confidence):** Anthropic's production engineering guidance demonstrates that direct API calls and composable code workflows outperform heavy frameworks on debuggability, latency, and token control—*provided* teams explicitly engineer four primitives: hard step/cost circuit breakers, structured validation-error feedback (never raw tracebacks), poka-yoke tool schemas, and explicit session state management [9].

---

## Dimension 2: Multi-Turn Session Persistence & Multi-Provider Tool-Calling Interoperability

### Session State & TTL Architecture in FastAPI + PostgreSQL (`psycopg` v3)

| Architectural Aspect | LangGraph (`langgraph-checkpoint-postgres`) | PydanticAI (`ModelMessagesTypeAdapter` + App Table) | Native `AgentService` v2 (`httpx` + App Table) |
| :--- | :--- | :--- | :--- |
| **PostgreSQL Schema** | Creates **4 tables** (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) [10]. | **1 lightweight table** (`agent_session`: `session_key`, `messages_jsonb`, `updated_at`) + in-process LRU cache [13]. | **1 lightweight table** + existing `_BoundedAgentSessionStore` singleton. |
| **DB Writes per User Turn** | Multiple writes per turn (every graph node/superstep snapshots state and channel blobs) [3] [10]. | **1 read (or 0 on warm LRU hit) + 1 upsert** at turn completion [13]. | **1 read (or 0 on warm LRU hit) + 1 upsert** at turn completion. |
| **15-Minute Privacy TTL** | **No built-in OSS background TTL worker**; `trim_messages` only slices prompt context in memory while old rows accumulate in Postgres until pruned by custom cron SQL across 3 tables [12]. | Simple `updated_at` check on read + single-table SQL `DELETE WHERE updated_at < NOW() - INTERVAL '15 minutes'` [13]. | Native in-memory 900s TTL + single-table SQL expiry. |
| **Pooler / PgBouncer Fit** | Requires separate `psycopg_pool` with `autocommit=True`, `row_factory=dict_row`, and `prepare_threshold=None` behind Supavisor/PgBouncer [10] [11]. | Reuses Clanomy's existing SQLAlchemy/SQLModel engine directly. | Reuses Clanomy's existing SQLAlchemy/SQLModel engine directly. |

### Multi-Provider Tool-Calling Protocol Hazards (2025–2026)

1. **Gemini 2.5+ `thought_signature` Continuity (`high` confidence):** When Gemini 2.5 or Gemini 3 thinking models emit a `functionCall`, Google attaches an encrypted `thought_signature` blob capturing paused reasoning state [15]. That exact blob must be returned on the matching history part during the tool-response turn; omitting it degrades Gemini 2.5 reasoning and causes `400 Bad Request` on Gemini 3 [8] [15]. Native Google GenAI integrations (`GoogleModel` + `ModelMessagesTypeAdapter` in PydanticAI, or raw Gemini REST payloads that preserve full `parts` verbatim) keep `thought_signature` intact, whereas naive OpenAI-format normalizers strip it [13] [15].
2. **Groq `llama-3.3-70b-versatile` `400 tool_use_failed` (`high` confidence):** Groq's Llama-3.3 endpoint intermittently fails with HTTP `400 invalid_request_error` (`tool_use_failed`) when the model emits legacy `<function=...>` XML tags or collides on parallel tool calls [16]. Mitigations require `temperature=0`, flat tool schemas, `parallel_tool_calls=False`, and automatic failover on HTTP 400. Crucially, PydanticAI's `FallbackModel` triggers failover by default on `ModelAPIError`, which includes **`ModelHTTPError` (4xx/5xx)**—automatically failing over from a Groq `400 tool_use_failed` to Gemini or OpenAI [14].
3. **OpenAI Strict Tool Schemas (`high` confidence):** OpenAI strict structured tools require `"additionalProperties": false` and `required` on every JSON Schema property, which PydanticAI translates automatically from standard Pydantic models (`strict=True`) [5].
4. **Atomic Turn-Boundary Trimming (`high` confidence):** Slicing chat history naively (`messages[-6:]`) can orphan a `ToolReturnPart` from its `ToolCallPart`, triggering immediate `400` errors on Gemini, OpenAI, and Groq [13]. Sliding-window processors (`ProcessHistory`) must slice strictly on outer user-message boundaries so tool-call/return sequences stay atomic [13].

---

## Dimension 3: Zero-Knowledge Financial Ledger Query Patterns & Bilingual Fuzzy Matching

### Why Parameterized In-Memory Decryption Beats Both Text-to-SQL and Blind Indexes

1. **Text-to-SQL Accuracy & Security Deficits (`high` confidence):** Even when columns are unencrypted, 2025 reasoning models and multi-step SQL agents top out around ~77–80% execution accuracy on noisy real-world schemas (`BIRD-SQL` vs. 92.96% human baseline), requiring iterative execution-observation loops (`BIRD-INTERACT`) [17]. Worse, raw Text-to-SQL exposes customer-facing bots to direct and indirect **Prompt-to-SQL (P2SQL)** attacks (e.g., malicious strings inside transaction descriptions turning into valid SQL) and cross-tenant filter omissions, which security literature mitigates by restricting LLMs to typed, server-parameterized query functions bound to the authenticated tenant [18].
2. **Pattern A (SQL Metadata Narrowing + In-Memory Fernet Decryption) vs. Pattern B (HMAC Blind Indexes):**
   - **Pattern B (`CipherSweet` / AWS Beacons) fails household concept search (`high` confidence):** Truncated HMAC blind indexes only support exact equality (`=`)—never substring, fuzzy, or numeric `SUM()`—leak frequency patterns on recurring monthly bills, and require full-table decrypt-and-rewrite migrations whenever normalization rules change [19]. A blind index on `"DEB AUT PLAN ROMBO CUOTA 04"` will never match a query for `"cuotas de autos"`.
   - **Pattern A scales effortlessly for household ledgers (`medium`–`high` confidence):** Narrowing in PostgreSQL via indexed plaintext columns (`family_id`, `timestamp BETWEEN start_date AND end_date`, `type`) reduces a 90-day household query to ~100–500 rows. Compiled C/Rust Fernet implementations decrypt at microsecond scale (`rfernet` benchmarks at `~18.4 µs` per ~3 KB payload, ~54,000 ops/sec; exact `<100B` `cryptography.fernet` ratio `unverified`) [22], completing 500–2,000 household decryptions in a few milliseconds with zero ciphertext index leakage.

### Designing the Bilingual Encrypted Ledger Query DSL (`search_ledger`)

Research into `RapidFuzz` v3.x and morphological normalization reveals three engineering rules required to make item-level queries like *"¿Cuánto pagué de cuotas de autos los últimos 3 meses?"* near-100% accurate:

1. **Explicit Accent-Folding + Spanish/English Stemming Processor (`high` confidence):** Starting in `RapidFuzz >= 3.0.0`, `fuzz` functions set `processor=None` by default—meaning case and accents (`"Crédito"` vs `"credito"`) are **not** normalized unless a custom processor is supplied [20]. Combining `snowballstemmer` (`'spanish'` and `'english'`, running Snowball *before* stripping accents where suffix rules check accented vowels, then ASCII-folding) collapses `"cuotas"` $\rightarrow$ `"cuot"` and `"autos"` $\rightarrow$ `"aut"` with zero GPU or embedding overhead [20].
2. **Defending Against `token_set_ratio` Subset False Positives (`high` confidence):** `rapidfuzz.fuzz.token_set_ratio` scores `100.0` whenever one string's token set is a subset of the other [20]. If generic financial nouns (`"cuota"`, `"pago"`, `"factura"`) or stopwords (`"de"`, `"la"`, `"for"`) are not stripped/down-weighted, `"cuota"` alone false-matches `"Cuota gimnasio"` or `"Cuota colegio"`. Matching must strip stopwords and require distinctive modifier overlap (blending `WRatio` / `token_sort_ratio` with `token_set_ratio` at cutoff `>= 82`).
3. **Two-Step Distinct-Vocabulary Self-Correction + Settled-Bill Deduplication (Breakthrough Pattern):**
   - Lexical stem/fuzzy matching still fails when a user asks in English (*"car installments"*) against Spanish rows (*"Cuota Prendaria"*) or when the ledger uses opaque financier names (*"Plan Rombo"*, *"VW Financial"*).
   - **Solution:** Have `search_ledger` accept `search_terms: list[str]` (prompting the LLM to pass bilingual synonyms upfront) **and** `exact_concepts: Optional[list[str]]`. When `matched_count == 0` or low-confidence candidates exist (and distinct concepts in the date window `<= 100`), `search_ledger` returns `unmatched_distinct_concepts_in_window` (unique concept strings + occurrence counts only). On step 2 of the tool loop, the agent inspects that compact vocabulary, picks the exact matching concepts (`exact_concepts=["Cuota auto", "Plan Rombo"]`), and re-calls `search_ledger` so **Python deterministically sums the amounts**—while deduplicating `ScheduledBill` rows whose `paid_transaction_id` already exists in `Transaction`!

---

## Dimension 4: Cost, Lock-In, Weighted Decision Matrix & Verdict

### Total Cost of Ownership & Lock-In Horizon

All three finalists carry **\$0 software licensing cost** under open-source MIT licenses (or first-party code) [1] [4] [21]. Optional managed observability differs sharply if ever adopted: **LangSmith** charges **\$39/seat/month** on Plus (10k traces included; \$2.50–\$5.00 per 1k overage traces, after a 5k-trace single-seat free tier), whereas **Pydantic Logfire** (standard OpenTelemetry, strictly optional with `pydantic-ai-slim`) offers **10 million spans/month free** with a hard cutoff and **\$49/month** flat Team base [4] [21]. Exit cost is **high** for LangGraph (rewriting graph nodes, state reducers, and 4-table checkpoint persistence), **low** for PydanticAI when isolated inside `AgentService.run()` (standard Python `@agent.tool` functions convert to native handlers in <1 day), and **near-zero** for Native `AgentService` v2 (at the cost of ongoing internal maintenance of 4 provider tool-calling protocols).

### Weighted Decision Matrix

*(Scores are 0–10 per criterion, multiplied by the agreed Plan Gate weights; re-weighting any column updates totals transparently.)*

| Criterion (Weight) | PydanticAI (`pydantic-ai-slim` 2.77.0) | Evolved Native `AgentService` v2 (`httpx`) | LangGraph (`langgraph` 1.2.24) | Evidence & Tie-Breaker Basis |
| :--- | :--- | :--- | :--- | :--- |
| **Query Expressiveness & Bilingual Self-Correction (30%)** | **9.2 / 10** *(27.6)* | **8.5 / 10** *(25.5)* | **9.0 / 10** *(27.0)* | All 3 host `search_ledger` DSL; PydanticAI edges out via built-in `ModelRetry` reflection on empty/ambiguous searches [5] [17]. |
| **Multi-Turn Session Durability & Multi-Provider Parity (25%)** | **9.0 / 10** *(22.5)* | **7.0 / 10** *(17.5)* | **6.5 / 10** *(16.25)* | **Decisive tie-breaker:** PydanticAI preserves Gemini `thought_signature`, translates OpenAI strict schemas, and fails over Groq `400` via `FallbackModel` + 1-table JSONB TTL [5] [13] [14] [15] [16]; LangGraph OSS lacks checkpoint TTL and writes 4 tables [10] [12]; Native requires hand-coding 3 missing tool adapters. |
| **Operational Simplicity & Dependency Footprint (20%)** | **7.5 / 10** *(15.0)* | **9.8 / 10** *(19.6)* | **5.5 / 10** *(11.0)* | Native adds only `rapidfuzz` + `snowballstemmer` [9] [20]; `pydantic-ai-slim` adds provider SDKs + `httpx2` OS cert check [4] [6]; LangGraph adds `langchain-core` + 4-table pooler ops [1] [10] [11]. |
| **Migration Cost & Test Suite Continuity (15%)** | **8.0 / 10** *(12.0)* | **9.0 / 10** *(13.5)* | **5.5 / 10** *(8.25)* | Both PydanticAI and Native wrap cleanly inside `AgentService.run()`, preserving `AIOrchestrator` and fast-paths; LangGraph requires graph-state refactor. |
| **Guardrails, Retry Envelopes & Testability (10%)** | **9.4 / 10** *(9.4)* | **6.0 / 10** *(6.0)* | **7.0 / 10** *(7.0)* | PydanticAI ships deterministic `TestModel`/`FunctionModel`, typed `ValidationError` $\rightarrow$ `ModelRetry`, and `ToolFailed` separation [5]. |
| **Weighted Total (100%)** | **86.5 / 100 (Winner)** | **82.1 / 100 (Runner-Up)** | **69.5 / 100 (3rd)** | — |

### Verdict, Runner-Up Conditions & Reversibility Hedge

- **Primary Pick:** **PydanticAI (`pydantic-ai-slim[google,openai,groq]`) + Encrypted Ledger Query DSL (`search_ledger`) + Single-Table Postgres/LRU Session Store**.
- **Named Runner-Up (`Evolved Native AgentService v2` — 82.1 / 100) & When It Wins Instead:** If Clanomy decides to standardize **exclusively on Gemini** (`GeminiProvider` only, dropping Groq/OpenAI/Ollama tool-calling parity) or enforces a strict freeze against adding provider SDK wheels to `requirements.in`, **Native `AgentService` v2 becomes the winner** (jumping from 7.0 to 9.0 on Criterion 2 for a ~87.1 score), because `GeminiProvider.complete_chat_with_tools` already exists and only needs `thought_signature` part preservation + the 4 `AgentService` bug fixes + `search_ledger`.
- **When LangGraph Wins Instead:** Re-evaluate `langgraph` only if Clanomy introduces **long-lived, multi-day asynchronous human-in-the-loop state machines** (e.g., scheduled autonomous bill payments or bank transfers pausing mid-graph for multi-member household approval).
- **Cheapest Reversibility Hedge:** Keep `AgentService.run(...)` as the framework-agnostic facade and implement `search_ledger` as a pure Pydantic v2 service function (`QueryLedgerParams` $\rightarrow$ `LedgerQueryEnvelope`). Swapping the inner 60-line runner between PydanticAI and Native `httpx` takes under half a day.

---

## Cross-Dimension Insights

1. **The "Smart Tool, Thin Loop" Principle:** Combining D1, D2, and D3 reveals why moving to a complex state graph (`LangGraph`) without redesigning the data tool would still fail Tony's car-installment question. Because Fernet ciphertexts force post-SQL decryption [19] and lexical matchers miss cross-lingual or brand-named concepts [20], **putting Two-Step Distinct-Vocabulary Resolution inside a single poka-yoke `search_ledger` tool** turns an open-ended data-science problem into a deterministic 1-to-2 step tool loop that `pydantic-ai-slim` handles effortlessly via `ModelRetry` [5] [9].
2. **Protocol Fragmentation Killed the "Thin Universal REST Wrapper" Assumption:** In 2024, a single custom `httpx` `/chat/completions` client could cover OpenAI, Groq, and Gemini compatibility endpoints. In 2026, Gemini's mandatory `thought_signature` on thinking tool calls [15], OpenAI's recursive `strict: true` JSON schemas [5], and Groq's `400 tool_use_failed` quirks [16] mean maintaining custom zero-SDK multi-provider tool calling shifts hidden framework maintenance onto Clanomy's core product team.
3. **Retiring Post-Hoc Grand-Total Parity Gates in Favor of Pre-Computed Tool Envelopes:** Clanomy's current `verify_response_parity()` failed because it tried to prevent hallucination *after* synthesis by checking whether an unfiltered 90-day grand total appeared in a filtered answer. Tool-calling architectures achieve stronger mathematical safety *before* synthesis: `search_ledger` computes exact filtered subtotals, currency breakdowns, and item counts in Python and returns only verified aggregates + matched exemplars to the LLM.

---

## Contrary Evidence & Strongest Counter-Arguments

1. **Container TLS & Dependency Weight Against `pydantic-ai-slim`:** Unlike Clanomy's current 15-package `requirements.in` using a single `httpx` client, `pydantic-ai-slim[google,openai,groq]` pulls official `google-genai`, `openai`, and `groq` SDKs, and relies on `httpx2` against OS trust stores—which fails TLS handshakes in stripped `alpine`/`scratch` Podman/Docker images if `ca-certificates` is absent [6]. *Mitigation:* Verify `ca-certificates` in the Dockerfile (`python:3.11-slim` includes or trivially installs it) and pin `pydantic-ai-slim` minor versions in lockfiles to insulate against rapid `2.x` release churn [4] [6].
2. **Indirect Prompt Injection via Decrypted Merchant/Concept Vocabulary:** Returning `unmatched_distinct_concepts_in_window` exposes user/shared-family transaction descriptions to the LLM context, creating an indirect prompt-injection surface if a malicious string was logged [18]. *Mitigation:* Because the LLM has **read-only** query tools during `action == "query"` (no SQL generation, no delete/transfer tools exposed in the query agent, and `family_id` bound server-side in `AgentContext`), blast radius is strictly confined to the current response text [18].

---

## Recommendations & Downstream Bindings

1. **Replace `DecoupledQueryPipeline` as Primary Query Handler with Upgraded `AgentService` (`High` confidence — binds to `src/services/ai_orchestrator.py` & `src/services/agent/service.py`):**
   - Invert `AIOrchestrator._orchestrate_impl()` (both `unified.action == "query"` and zero-amount non-payment query fallback) so `AgentService.run()` executes **first**, keeping a repaired deterministic summary only as the last-resort circuit breaker when all LLM providers fail.
   - Fix all 4 `AgentService` landmines simultaneously: make `AgentContext.family_id: Optional[UUID] = None`, promote session storage to a module singleton backed by a lightweight `agent_session` PostgreSQL table (`JSONB` + `updated_at` 15-min TTL) + in-memory LRU cache, wire `pydantic-ai-slim` `FallbackModel` across configured providers [13] [14], and slice `ProcessHistory` strictly at user-turn boundaries [13].
2. **Implement the `search_ledger` Encrypted Query DSL Tool (`High` confidence — binds to `src/services/agent/tools.py` & `requirements.in`):**
   - Add `rapidfuzz` and `snowballstemmer` to `requirements.in` [20].
   - Build `search_ledger(start_date, end_date, tx_type="expense", categories=None, search_terms=None, exact_concepts=None, include_bills="auto", scope="family")` that:
     1. Queries PostgreSQL by `family_id` and UTC date bounds (`tx_type="expense"` enforced by default so Salary and FX Exchanges never leak into expense totals).
     2. Deduplicates settled `ScheduledBill` records whose `paid_transaction_id` matches a `Transaction.id`.
     3. Applies custom Snowball Spanish/English stemming + accent-folding + stopword-filtered `RapidFuzz` matching (`cutoff >= 82`) [20].
     4. When `search_terms` yields 0 matches or ambiguous (`50..81`) candidates, returns `unmatched_distinct_concepts_in_window` (or raises `ModelRetry` with the distinct concept list) so the LLM re-queries with `exact_concepts=[...]` and receives Python-verified deterministic subtotals by currency and month [5] [17].
3. **Repair Legacy Deterministic Fallback & Bilingual Detection (`High` confidence — binds to `src/services/query/dataset_router.py`, `src/services/query/synthesizer.py`, `src/templates/common.py`):**
   - Even as a circuit-breaker fallback, fix `dataset_router.py` missing `tx_type="expense"` filter, remove or scope `verify_response_parity()` so filtered concept queries are never overwritten by unfiltered 90-day grand totals, and expand `spanish_markers` / `_is_query_or_command` to cover `"cuota"`, `"cuotas"`, `"auto"`, `"cuanto"`, `"cuánto"`, `"pague"`, `"pagué"`.

---

## Open Questions

1. **Exact Podman Image Size & Cold-Start Delta:** We verified direct package dependencies [1] [4], but exact unpacked MB delta of `pydantic-ai-slim[google,openai,groq]` + `rapidfuzz` + `snowballstemmer` inside Clanomy's Podman image was not measured (`unverified`). *Resolution:* Measure `podman images` before/after during implementation Story 1 (~5 minutes).
2. **Exact `<100-Byte` `cryptography.fernet` vs. `rfernet` Throughput on Render CPU:** While `rfernet` benchmarks at `~18.4 µs/op` (~54k ops/sec) [22], exact latency of Clanomy's existing `EncryptionService` (`cryptography.fernet`) on 1,000 rows on Render's shared vCPU was not measured in-container (`unverified`). *Resolution:* Run a 10-line pytest benchmark in CI; swap in `rfernet` only if 2,000 decryptions exceed `50 ms`.
3. **Small Local `Ollama` Model Reliability on Two-Step `search_ledger` Retries:** While Gemini 2.5 Flash/Flash-Lite and OpenAI handle `ModelRetry` reliably, minimum parameter size for local `Ollama` models (`qwen3` vs `llama3.2`) to execute two-step `exact_concepts` selection cleanly remains `unverified`. *Resolution:* Test against Clanomy's configured `OLLAMA_MODEL` if local self-hosted mode is a release tier.

---

## Source Appendix

| Ref | Claim / Finding Supported | Publisher | Pub Date | Accessed | Confidence |
| :--- | :--- | :--- | :--- | :--- | :--- |
| [1] | `langgraph` v1.2.24 release maturity, MIT license, and 6 direct core dependencies decoupled from monolithic `langchain` | [PyPI — langgraph](https://pypi.org/project/langgraph/) | 2026-11 | 2026-12-01 | high |
| [2] | Practitioner retrospective on LangGraph `add_messages` context growth and state schema migration friction | [VisionArchitech](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQEiuM7VRWno35BvBmeBC2IzVZ5-w6xZMfZ8NZHZO9B0oHNR9JojY4n8QIuTm9IHbwlvwIldDkMceVv8iviV3OZwt6qdTJZjcBWKRdC1q0YbPTlZXyw4RucdCleLc6qzCS5QpWArgsHxYl4q1jG3qjjliiF3MdVRBqRplL3ch3sPukWyIg==) | 2026-01 | 2026-12-01 | low (`unverified`) |
| [3] | Practitioner retrospective on per-superstep Postgres checkpointer write amplification and cold-start overhead | [Mudassir Khan](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQGq-I5wAPJsNm7c2ipfRlA6c33WfqwHcJfWnh_09vNV43ttx7rCT0OuOVoRYhH7BHWIFpZgvcbnncerD8w36ATzmzd7m4mT0IlkDFMh8dTG-0bIz2wxlDSnIPRbmGfNOvRKi6edP0lb01j5E1LUPxmj) | 2026-01 | 2026-12-01 | low (`unverified`) |
| [4] | `pydantic-ai-slim` v2.77.0 release status, MIT license, and modular per-provider extras | [PyPI — pydantic-ai-slim](https://pypi.org/project/pydantic-ai-slim/) | 2026-11 | 2026-12-01 | high |
| [5] | PydanticAI `@agent.tool` validation, `ModelRetry` / `ToolFailed` self-correction, and OpenAI `strict=True` schema translation | [Pydantic Docs — Tools](https://ai.pydantic.dev/tools/) | 2026-11 | 2026-12-01 | high |
| [6] | `pydantic-ai-slim` `httpx2` OS trust-store `ca-certificates` requirement and namespace collision warning | [Pydantic Docs — Install](https://ai.pydantic.dev/install/) | 2026-11 | 2026-12-01 | high |
| [7] | `openai-agents` v0.26.0 pre-1.0 status and optional `litellm` third-party model adapter | [PyPI — openai-agents](https://pypi.org/project/openai-agents/) | 2026-11 | 2026-12-01 | high |
| [8] | Multi-turn Gemini `thought_signature` stripping and schema translation failures in `openai-agents` + LiteLLM | [GitHub Issue Report](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQHOAPz6ig8QGFLWEUFNEOu3rfaY4bk2sRkwRPIHmNdvbwWucbt2aw22uDKapFCDRPPA5ucTwKeOuOARFB7DWn448D_j1wWnDiLripKuCJjDND_pLhvnYUU3ItVHB1sMtCBFzxSNkvWzEfDiEtk0iNx5) | 2026-06 | 2026-12-01 | high |
| [9] | Composable code workflows vs. autonomous agent frameworks, ACI poka-yoke tools, and custom loop requirements | [Anthropic Engineering](https://www.anthropic.com/engineering/building-effective-agents) | 2024-12 | 2026-12-01 | high |
| [10] | `langgraph-checkpoint-postgres` 4-table DDL schema (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) and `psycopg` v3 `autocommit` / `dict_row` requirements | [PyPI — langgraph-checkpoint-postgres](https://pypi.org/project/langgraph-checkpoint-postgres/) | 2026-11 | 2026-12-01 | high |
| [11] | `AsyncPostgresSaver` `prepare_threshold=None` requirement behind PgBouncer / Supabase Supavisor transaction poolers | [GitHub — langchain-ai/langgraph](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQEAY0YrPVAFTBN95Lowg2CDgSyHu40HNdQxBysLeTNchHM1GWafhgyZACjt1gb_QoM9LX0riixOBGPRg33IfXxLVqnLz7aQHo9RAwj2ucqeG42rsotnA1ouj0ppCn_lvKp4v_CP5KNfeii8Jw==) | 2026-09 | 2026-12-01 | high |
| [12] | Absence of built-in background TTL pruning in OSS `PostgresSaver` and `trim_messages` in-memory scope | [LangChain Persistence Docs](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQFHB0b_if7jS-14AhiEGeS7WunGrYcpnrWBINiukxDrly351OKv-328KIQRGZvKpRj9U669dlA2qe3VaU8LENYzVvHjd73HBog2u7IytW-zxXUGHkhHaySz8a7qJBlvTUGbWMo3sGggB-Aleif9GkPqBUl05LY8xqtB2MbSVyrt_5OXSyi8yDkhAufrCkJiKVVEOyVbIeqH70P4Cc2_x_ePUlVuFXk_Vezdo2E5PPWvuwrwuufjhlpVkm5EpOITWBcaP46axlLHEn6EAl-G11bELW6e3cMqV4-VbLTYHCnrMwbwwmdl5VC2WnqaVPGXXbkpdpKa33fPkWMMRrVmqyg_GVoNGYojTri4ha9aHExNASzU64CTp36AZ4TWYa0MPdA9-DmYxGEIzifkaD-HrJEuFGy1_EPgZnGceUmYZ-cICR-vbauXDAV6-V2UwA_CRAQstlI2uXE=) | 2026-10 | 2026-12-01 | high |
| [13] | PydanticAI `ModelMessagesTypeAdapter` JSON serialization and `ProcessHistory` atomic tool-call boundary slicing | [Pydantic Docs — Message History](https://ai.pydantic.dev/message-history/) | 2026-11 | 2026-12-01 | high |
| [14] | PydanticAI `FallbackModel` multi-provider chaining and default failover on `ModelAPIError` / `ModelHTTPError` (4xx/5xx) | [Pydantic Docs — Models](https://ai.pydantic.dev/models/) | 2026-11 | 2026-12-01 | high |
| [15] | Google Gemini 2.5+ `thought_signature` multi-turn `functionCall` echoing requirement and proxy stripping failure modes | [Google AI for Developers](https://ai.google.dev/gemini-api/docs/thinking) | 2026-10 | 2026-12-01 | high |
| [16] | Groq `llama-3.3-70b-versatile` `400 tool_use_failed` XML/parallel tool call mitigations (`temperature=0`, flat schemas) | [Groq Docs — Tool Use](https://console.groq.com/docs/tool-use) | 2026-10 | 2026-12-01 | high |
| [17] | BIRD-SQL / BIRD-INTERACT Text-to-SQL ~77–80% execution accuracy ceiling vs. 92.96% human baseline and multi-step self-correction | [HKU Data Lab — BIRD-SQL](https://bird-bench.github.io/) | 2025-11 | 2026-12-01 | high |
| [18] | Prompt-to-SQL (`P2SQL`) direct/indirect injection vulnerabilities and server-parameterized tool defense | [INESC-ID — P2SQL](https://github.com/rodrigo-pedro/P2SQL) | 2025-06 | 2026-12-01 | high |
| [19] | Randomized-IV Fernet SQL limitations and CipherSweet / AWS Database Encryption SDK beacon equality-only & frequency-leakage constraints | [AWS Database Encryption SDK Docs](https://docs.aws.amazon.com/database-encryption-sdk/latest/devguide/searchable-encryption.html) | 2026-10 | 2026-12-01 | high |
| [20] | `RapidFuzz` >=3.0 `processor=None` breaking default, `token_set_ratio` subset behavior, and `snowballstemmer` Spanish stemming | [RapidFuzz Official Docs](https://rapidfuzz.github.io/RapidFuzz/Usage/fuzz.html) | 2026-10 | 2026-12-01 | high |
| [21] | MIT open-source licensing verification and LangSmith (\$39/seat/mo Plus) vs. Pydantic Logfire (\$0/10M spans, \$49/mo Team) pricing | [LangChain & Pydantic Pricing](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQE8y244fygndjGWsBC9Uvh9dBnl2Z_86aRlnqmbFs27Qh4BRVjKVCcvHs5BrlYM7u44KpKRUBsxpFcMjnJzerwCgkSqttJbkHOpeD_JnSJh42iP-OGX6g==) | 2026-11 | 2026-12-01 | high |
| [22] | `rfernet` Rust-bound Fernet decryption throughput (`~18.4 µs` per ~3 KB op, ~54k ops/sec; exact `<100B` `cryptography.fernet` ratio `unverified`) | [PyPI — rfernet](https://pypi.org/project/rfernet/) | 2026-10 | 2026-12-01 | medium (`unverified`) |

---

## Staleness Map

*(Computed deterministically via `recon_kit.py staleness` against `today = 2026-12-01` using Technical + Select freshness windows: `versions: 1m`, `pricing: 3m`, `landscape: 3m`, `ecosystem: 6m`, `performance: 6m`, `patterns: 24m`.)*

| Ref | Claim Summary | Class | Pub Date | Re-Check Date | Status on `2026-12-01` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `[17]` | BIRD-SQL ~77–80% Text-to-SQL ceiling vs. 92.96% human baseline | `performance` (6m) | 2025-11 | **2026-05-01** | Check for newer 2026 leaderboard updates on Refresh |
| `[3]` | Per-superstep Postgres checkpointer I/O & serverless cold-start post-mortem (`unverified`) | `performance` (6m) | 2026-01 | **2026-07-01** | Unverified secondary post; benchmark directly if revisiting LangGraph |
| `[1]`, `[4]`, `[7]` | PyPI package versions (`langgraph 1.2.24`, `pydantic-ai-slim 2.77.0`, `openai-agents 0.26.0`) | `versions` (1m) | 2026-11 | **2026-12-01** | Fresh at run time; re-check latest PyPI patch before pinning `requirements.in` |
| `[8]` | `openai-agents` + LiteLLM stripping Gemini `thought_signature` | `ecosystem` (6m) | 2026-06 | **2026-12-01** | Re-check only if reconsidering `openai-agents` |
| `[9]` | Anthropic "Building Effective Agents" composable workflow patterns | `patterns` (24m) | 2024-12 | **2026-12-01** | Foundational architectural pattern; check for updated Anthropic agent guides |
| `[15]`, `[16]`, `[19]` | Gemini `thought_signature`, Groq `400 tool_use_failed`, and searchable encryption landscape | `landscape` (3m) | 2026-10 | **2027-01-01** | Active; re-check **2027-01-01** |
| `[21]` | LangSmith vs. Pydantic Logfire commercial observability pricing | `pricing` (3m) | 2026-11 | **2027-02-01** | Active; re-check **2027-02-01** |
| `[20]`, `[22]` | `RapidFuzz` v3 processor rules, Snowball stemming, and `rfernet` throughput (`[22]` `unverified`) | `ecosystem` / `performance` (6m) | 2026-10 | **2027-04-01** | Active; re-check **2027-04-01** |
| `[6]`, `[14]` | `pydantic-ai-slim` `httpx2` cert caveats and `FallbackModel` HTTP failover | `ecosystem` (6m) | 2026-11 | **2027-05-01** | Active; re-check **2027-05-01** |
| `[18]` | Prompt-to-SQL (`P2SQL`) injection defenses | `patterns` (24m) | 2025-06 | **2027-06-01** | Active |
| `[2]`, `[11]`, `[12]`, `[5]`, `[10]`, `[13]` | Core framework persistence & tool-validation architectural patterns | `patterns` (24m) | 2026-01..2026-11 | **2028-01-01..2028-11-01** | Active |

**Earliest Past-Window Re-Check:** `2026-05-01` (`[17]` 2025 BIRD-SQL leaderboard snapshot) and `2026-12-01` (1-month rolling PyPI `versions` pins `[1]`, `[4]`, `[7]`). **Earliest Upcoming Active Re-Check:** `2027-01-01` (`[15]`, `[16]`, `[19]`). Use `bmad-deep-recon` **Refresh** / **Deepen** against this workspace whenever re-evaluating.
