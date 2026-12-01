# Deferred Work

## Open Items

### Deferred from: code review of 1-1-project-initialization-containerized-environment.md (2026-05-09)

- **Performance/Permission issues with Windows volume bind**: `volumes: - .:/app` on Windows can be slow or cause file lock issues in some Podman/Docker setups. This is a known environmental quirk for local development on Windows.

### Deferred from: code review of 1-3-multi-tenant-database-schema-sqlmodel.md (2026-05-09)

- **Lack of Alembic/Migrations**: `create_all` is used for dev but no migration strategy (Alembic) is introduced for production readiness.

---

## Resolved Items

### Resolved from: code review of 2-1-faster-whisper-transcription-service.md (2026-06-06)

- **Hardcoded transcription settings**: The parameters for transcription (e.g. beam_size=5) are hardcoded, preventing runtime custom configuration or tuning of transcription settings like temperature, VAD, or timestamp generation. *(Resolved: Added configuration variables in config.py and passed to whisper_service)*
- **Lack of concurrency limits**: Running CPU-bound transcription in threads using `asyncio.to_thread` without task queues or concurrent worker limits exposes the host system to CPU thrashing under concurrent load. *(Resolved: Added asyncio.Semaphore to whisper_service)*

### Resolved from: code review of 2-2-ollama-json-extraction-service.md (2026-06-06)

- **Missing LLM request retry/fallback mechanisms**: In case of transient connection timeouts or LLM hallucination failures, the service raises an immediate ExtractionError instead of utilizing automated request retry (with backoff) or attempting secondary local models. *(Resolved: Integrated tenacity retry with exponential backoff)*
- **Lack of secondary parsing fallback on Pydantic validation failure**: If Pydantic validation of the LLM response fails, the raw LLM output is discarded instead of attempting regex extraction or secondary prompts to recover the values. *(Resolved: Implemented fallback regex extractor on validation errors)*

### Resolved from: code review of 2-3-the-3-second-rule-orchestrator.md (2026-06-06)

- **Missing Concurrency Lock on WhisperModel Transcription**: Multiple concurrent voice notes might call `model.transcribe` concurrently on the singleton `WhisperModel` which is not thread-safe. *(Resolved: Added threading.Lock around model.transcribe in WhisperService)*
- **Resource Inefficiency: Single-use AsyncClient**: A new `httpx.AsyncClient` is created for every orchestration task instead of using a shared client. *(Resolved: Created HTTPClientManager singleton connection pool and refactored services)*

### Resolved from: code review of 2-4-transaction-persistence-with-encryption.md (2026-06-06)

- **Logging raw exception exposes potential database context details**: Logging raw `e` directly in `logger.error` might expose internal database error details if database connection parameters or SQL statement details are embedded in the exception object. *(Resolved: Sanitized exception logs in AIOrchestrator and AccountService)*

## Deferred from: code review of 8-1-database-schema-extension-for-transaction-types.md (2026-08-25)
- Dangerous Defaulting for Ambiguous Input: Architecture says ambiguous inputs default to expense rather than triggering fallback.
- Incomplete Mathematical Fallback: Savings rate formula has no definition for zero/negative income.

## Deferred from: code review of 8-3-income-voice-and-text-logging-orchestrator (2026-08-25)
* Brittle Test Mocks — mock_llm_responses relies on hardcoded substring checks (e.g. "salary"), which is fragile but pre-existing.

## Deferred from: code review of 8-4-conversational-net-cash-flow-queries (2026-08-25)
- Fragile Intent Hardcoding - AIOrchestrator uses inline lists for intent routing - deferred, pre-existing
- LLM Output Brittleness - Massive Literal for intent field - deferred, pre-existing
## Deferred from: code review of 7-1-database-schema-expansion-for-subscriptions.md (2026-08-26)
- Clunky Timezone Handling and Missing Tests: Timezone awareness is band-aided in domain logic and lacks test coverage.
- Missing Indexes for Background Jobs: plan_type and 	rial_ends_at lack indexes, causing full table scans for cron jobs.

## Deferred from: code review of 7-2-quota-gating-and-upgrade-prompt (2026-08-26)
- _is_query_or_command relies on naive string matching
- _is_query_or_command bypasses quota checks for anything flagged as a command

## Deferred from: code review of 7-3-telegram-stars-invoice-generation.md (2026-08-26)
- Destructive Ledger Alteration on Member Exit [src/services/family_service.py]
- Unbounded Invite Generation [src/services/family_service.py]

## Deferred from: code review of 7-4-payment-verification-webhook-handler (2026-08-26)
- Local import in webhook function [src/api/routes/telegram.py] — Shoving imports inside function adds overhead, but it's a pre-existing architectural choice in the project.

## Deferred from: code review of 7-5-trial-lifecycle-notifications-and-scheduler (2026-08-26)
- Sequential Blocking Network Calls [src/services/notification_scheduler.py]
- Plague of Inline Imports [src/api/routes/telegram.py]
- Bizarre Secret Token Re-Use [src/api/routes/telegram.py]

## Deferred from: code review of backend_audit_remediation.md (2026-11-02)
- **`ScheduledBill` migration semantics on `leave_family` / `remove_member`**: In `family_service.py`, `leave_family` and `remove_member` only migrate `Transaction` records to the new solo workspace. Household-level scheduled bills remain associated with the family workspace. Deferred pending product clarification on household vs personal bill ownership.
- **Active Pro subscription check in `join_family_via_invite`**: In `family_service.py:join_family_via_invite`, deleting a solo family does not check for active Paddle subscriptions (`paddle_subscription_id`), unlike `leave_family` which blocks leaving with `LEAVE_FAMILY_ADMIN_ACTIVE_PRO_BLOCKED`. Pre-existing behavior deferred for future subscription guardrail hardening.
- **Modular extraction of `_handle_callback_query` to external file**: `_handle_callback_query` was modularized inside `src/api/routes/telegram.py` to preserve legacy mock targets in `test_telegram_bills_interactive.py`. Moving to a separate file deferred to avoid cascading test mock refactoring.


- source_spec: `_bmad-output/implementation-artifacts/27-1-dependencies-podman-tls-readiness-agent-session-sqlmodel-and-migration-0014.md`
  summary: Replace single global asyncio.Lock held across asyncio.to_thread DB calls in HybridAgentSessionStore with per-key locking or non-blocking DB I/O.
  evidence: Verified in src/services/agent/session_store.py:157-245; serializes concurrent users on the same worker under slow DB I/O.
- source_spec: `_bmad-output/implementation-artifacts/27-1-dependencies-podman-tls-readiness-agent-session-sqlmodel-and-migration-0014.md`
  summary: Surface or handle DB deletion failures in HybridAgentSessionStore._db_delete_session so failed deletes do not allow stale sessions to reappear on cold read.
  evidence: Verified in src/services/agent/session_store.py:133-142; exceptions are logged and swallowed.
- source_spec: `_bmad-output/implementation-artifacts/27-2-bilingual-encrypted-ledger-query-dsl-settled-bill-deduplication-and-two-step-self-correction.md`
  summary: Segregate or net income vs expense amounts when execute_search_ledger is called with tx_type="all".
  evidence: Verified in src/services/agent/tools.py; currently totals_dec adds positive income and expense amounts together when tx_type="all".
- source_spec: `_bmad-output/implementation-artifacts/27-2-bilingual-encrypted-ledger-query-dsl-settled-bill-deduplication-and-two-step-self-correction.md`
  summary: Apply scope="personal" user_id filtering before MAX_DECRYPTED_RECORDS truncation and surface a records_truncated flag when capped.
  evidence: Verified in src/services/agent/tools.py; truncation currently precedes personal-scope filtering.
- source_spec: `_bmad-output/implementation-artifacts/27-2-bilingual-encrypted-ledger-query-dsl-settled-bill-deduplication-and-two-step-self-correction.md`
  summary: Sanitize decrypted concept strings via _sanitize_concept_for_prompt before returning them in search_ledger payloads.
  evidence: Verified in src/services/agent/tools.py; distinct_concepts_in_window and exemplars currently include raw concept strings.
- source_spec: `_bmad-output/implementation-artifacts/27-3-pydanticai-multi-provider-agentservice-refactor-and-atomic-process-history.md`
  summary: Guard _extract_tools_used against malformed ToolCallPart JSON args and capture RetryPromptPart telemetry.
  evidence: Verified in src/services/agent/service.py; part.args_as_dict() is called without try/except and RetryPromptPart is not recorded in tools_used.
- source_spec: `_bmad-output/implementation-artifacts/27-4-aiorchestrator-primary-agent-routing-inversion-parity-gate-repair-and-spanish-hardening.md`
  summary: Handle resolve_category_alias("other") on expense-only routes in DatasetRouter without mapping to "Other Income".
  evidence: Verified in src/services/query/dataset_router.py; resolve_category_alias("other") returns "Other Income" while tx_type="expense".
- source_spec: `_bmad-output/implementation-artifacts/27-4-aiorchestrator-primary-agent-routing-inversion-parity-gate-repair-and-spanish-hardening.md`
  summary: Support multiple category_hints/concept_hints and concept filtering on ScheduledBill in DatasetRouter.
  evidence: Verified in src/services/query/dataset_router.py; only index 0 hints are used and _fetch_scheduled_bills does not filter by concept_hints.
