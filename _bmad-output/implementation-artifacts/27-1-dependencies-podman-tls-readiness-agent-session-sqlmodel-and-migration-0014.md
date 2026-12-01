---
story_id: "27.1"
epic_id: "27"
title: "Dependencies, Podman TLS Readiness, AgentSession SQLModel & Migration 0014"
status: "done"
baseline_commit: "af008a3dd9aa0eca3ea7b5e8d512697d56fb8be2"
priority: "high"
author: "Winston, Amelia, Vex & Murat"
date: "2026-12-01"
spec_ref: "_bmad-output/specs/spec-conversational-ledger-orchestration/SPEC.md"
---

# Story 27.1: Dependencies, Podman TLS Readiness, `AgentSession` SQLModel & Migration `0014`

## 1. Overview & Context

Deep Recon (`technical-conversational-ledger-orchestration-2026-12-01`) selected `pydantic-ai-slim[google,openai,groq]` (`>=2.77.0`), `rapidfuzz` (`>=3.0.0`), and `snowballstemmer` (`>=2.2.0`) paired with a single-table PostgreSQL (`JSONB` + 15-minute TTL) + module-singleton LRU session store (`HybridAgentSessionStore`).

Currently in `src/services/agent/service.py` and `src/services/ai_orchestrator.py#L538`:
- `AIOrchestrator._run_agentic_query()` instantiates `AgentService()` per message, and `AgentService.__init__` creates a new in-memory `_BoundedAgentSessionStore()` instance per call—causing 100% session memory loss after every turn and zero persistence across Render container restarts or multi-worker processes.
- `pydantic-ai-slim` uses `httpx2` against the OS trust store, requiring `ca-certificates` inside minimal Podman/Docker images (`NFR22`).

---

## 2. User Story & Acceptance Criteria

### User Story
As a Platform & Security Engineer,  
I want `pydantic-ai-slim`, `rapidfuzz`, and `snowballstemmer` pinned cleanly with container TLS trust certificates and an RLS-protected `agent_session` PostgreSQL table,  
So that multi-turn agent sessions survive server restarts and multi-worker deployments while strictly honoring Clanomy's 15-minute privacy decay and Podman build reliability.

### Acceptance Criteria
- [x] **AC 27.1.1 (Slim Dependencies & Lockfile Hygiene):** Add `pydantic-ai-slim[google,openai,groq]>=2.77.0`, `rapidfuzz>=3.9.0`, and `snowballstemmer>=2.2.0` to `requirements.in` (and compiled `requirements.txt` if tracked), ensuring monolithic `pydantic-ai` is NOT co-installed (`AD-6`, `NFR22`).
- [x] **AC 27.1.2 (Podman / Container Trust Store):** Verify/update `Dockerfile` so OS `ca-certificates` is installed in the runtime image layer for `httpx2` TLS verification.
- [x] **AC 27.1.3 (`AgentSession` SQLModel):** Add `AgentSession` to `src/db/models.py` (`__tablename__ = "agent_session"`) with `session_key: str` (PK, `"{family_id or 'solo'}:{user_id}"`), `family_id: Optional[UUID]` (indexed), `user_id: UUID` (indexed), `messages_json: str` / `JSONB` (using `sa.JSON().with_variant(postgresql.JSONB(), "postgresql")` so both PostgreSQL and SQLite test suites work seamlessly), and `updated_at: datetime` (UTC, indexed).
- [x] **AC 27.1.4 (Alembic Migration `0014` + RLS):** Create `alembic/versions/0014_add_agent_session_table.py` (down_revision `0013_paddle_subscriptions`) creating `agent_session`, indexes, and enabling PostgreSQL Row-Level Security (`ALTER TABLE agent_session ENABLE ROW LEVEL SECURITY; REVOKE ALL ON agent_session FROM anon, authenticated;`) matching `0004` and `0007`.
- [x] **AC 27.1.5 (`HybridAgentSessionStore` Singleton & 15-Min TTL):** Create `src/services/agent/session_store.py` providing a module-level singleton `get_agent_session_store()` backed by an in-memory LRU cache (`max_sessions=1000`) + `agent_session` DB persistence, expiring idle sessions (`>900s`) on read (deleting expired DB row) and exposing `purge_expired_sessions(ttl_seconds=900)` wired into `/api/internal/jobs/trial-lifecycle` (`src/api/routes/internal_jobs.py`).
- [x] **AC 27.1.6 (Unit Tests):** Add unit tests in `tests/unit/test_agent_session_store.py` verifying singleton survival across `AgentService()` re-instantiations, DB fallback when LRU is cold, `>900s` TTL expiration, and `clear_session()`.


## Review Triage Log

| Layer | Finding | Verdict | Route | Evidence |
|---|---|---|---|---|
| verification-gap | `tests/db/test_migrations.py` asserts `0013_paddle_subscriptions` and skips `agent_session` columns | high | patch | Verified by running `pytest tests/db/test_migrations.py`; 3 tests failed on stale revision ID. Patched to `0014_add_agent_session_table` and added `PRAGMA table_info(agent_session)` checks. |
| verification-gap | `tests/api/test_internal_jobs.py` does not verify `purge_expired_sessions` / `purged_agent_sessions` | medium | patch | Pre-verified by verification-gap; added `test_trial_lifecycle_purges_expired_agent_sessions`. |
| verification-gap | `HybridAgentSessionStore` `max_turns` truncation and `max_sessions` LRU eviction unverified | medium | patch | Pre-verified by verification-gap; added `test_max_turns_sliding_window_truncation` and `test_max_sessions_lru_eviction`. |
| verification-gap / blind-hunter | `AgentService.__init__` ignores `ttl_seconds` and `HybridAgentSessionStore` import unused | low | patch | Verified in `src/services/agent/service.py:111-119`; patched to instantiate `HybridAgentSessionStore(ttl_seconds=ttl_seconds)` when `ttl_seconds != 900`. |
| edge-case-hunter | `_put_lru` raises `KeyError` when `max_sessions <= 0` | low | patch | Verified in `session_store.py:79`; guarded with `self._max_sessions > 0` and `while self._sessions and ...`. |
| edge-case-hunter | `history[-self._max_turns:]` returns full list when `max_turns <= 0` | low | patch | Verified in `session_store.py:188,220`; guarded via `_bound_history` returning `[]` when `max_turns <= 0`. |
| edge-case-hunter | Cold-LRU `append_turn` overwrites DB history on transient DB read failure | medium | patch | Verified in `session_store.py:90-100,210-223`; `_db_get_session` now returns `(ok, result)` and `append_turn` skips DB upsert if `not ok`. |
| edge-case-hunter | Concurrent `_db_upsert_session` insert hits `IntegrityError` and drops turn | medium | patch | Verified in `session_store.py:113-131`; caught `IntegrityError`, rolled back, re-fetched row, and updated. |
| blind-hunter | Single `asyncio.Lock` held across `asyncio.to_thread` DB calls | low | defer | Verified in `session_store.py:157-245`; serializes concurrent users on the same worker under slow DB I/O. Deferred as pre-existing locking pattern matching `_BoundedAgentSessionStore`. |
| blind-hunter | Cross-worker stale LRU reads in `append_turn` | false | — | By design per Architecture Section 22 (AD-4): LRU serves 0-DB-read warm hits. |
| blind-hunter | Shallow history copy allows in-place cache mutation | low | — | Unlikely in normal use; callers do not mutate returned history dicts. |
| blind-hunter | Swallowed DB errors in `_db_delete_session` / `_db_purge_expired` | low | defer | Verified in `session_store.py:133-154`; `_db_purge_expired` intentionally avoids failing `/trial-lifecycle` with 500. |
| blind-hunter | Unencrypted `messages_json` and missing FKs on `AgentSession` | false | — | Plaintext JSONB + 15-min TTL + RLS is explicitly required by AC 27.1.3 & AC 27.1.4. |
| blind-hunter | `requirements.txt` not updated | false | — | `requirements.txt` was updated (+100 lines via `pip-compile`), only excluded from the diff file. |
| blind-hunter | `purge_expired_sessions` shares `try/except` in `trigger_trial_lifecycle_job` | low | — | `_db_purge_expired` already catches DB exceptions internally. |
