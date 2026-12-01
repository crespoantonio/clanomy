---
story_id: "27.3"
epic_id: "27"
title: "PydanticAI Multi-Provider AgentService Refactor & Atomic ProcessHistory"
status: "done"
baseline_commit: "7e1e41551e1df8da368c1e21c9677dbf100ce6dd"
priority: "high"
author: "Winston, Amelia & Murat"
date: "2026-12-01"
spec_ref: "_bmad-output/specs/spec-conversational-ledger-orchestration/architecture-diagrams.md"
---

# Story 27.3: PydanticAI Multi-Provider `AgentService` Refactor & Atomic `ProcessHistory`

## 1. Overview & Context

Our pre-Deep-Recon code audit of `src/services/agent/service.py` and `src/services/agent/tools.py` uncovered four critical defects:
1. `AgentContext.family_id: UUID` (non-optional) raises `ValidationError` whenever `family_id` is `None`.
2. `self.session_store` was created fresh per `AgentService()` instance instead of sharing `HybridAgentSessionStore`.
3. `self.provider` hardcoded `GeminiProvider()`, ignoring `settings.LLM_PROVIDER` (`groq`, `openai`, `ollama`).
4. Naive message-count slicing risks orphaning `ToolReturnPart` from `ToolCallPart` or dropping Gemini 2.5+ `thought_signature` blobs (`NFR21`).

This story refactors `AgentService.run()` internally onto `pydantic-ai-slim` while keeping `AgentService.run(...)`'s external signature intact as Clanomy's reversibility facade (`AD-1`, `AD-2`, `AD-3`).

---

## 2. User Story & Acceptance Criteria

### User Story
As a Household Member,  
I want the conversational financial assistant to seamlessly call ledger tools, remember my last 3 turns without context corruption, and automatically fail over across AI providers if one hiccups,  
So that multi-turn financial conversations remain fast, accurate, and resilient across Gemini, Groq, OpenAI, and Ollama.

### Acceptance Criteria
- [x] **AC 27.3.1 (Safe `AgentContext` & Effective Tenant Resolution):** Update `AgentContext.family_id` in `src/services/agent/tools.py` to `Optional[UUID] = None` with a `effective_family_id` property (`self.family_id or self.user_id`), eliminating `ValidationError` crashes for solo/dry-run invocations.
- [x] **AC 27.3.2 (`pydantic-ai-slim` `FallbackModel` Builder):** Implement a model resolver in `src/services/agent/service.py` constructing a `FallbackModel` ordered by `settings.LLM_PROVIDER` across available credentials (`GoogleModel`, `GroqModel` with `temperature=0.1` and `parallel_tool_calls=False`, `OpenAIChatModel`, `OllamaModel`), automatically failing over on `ModelAPIError` / `ModelHTTPError` (4xx/5xx, including Groq `400 tool_use_failed`). Allow injecting a test `Model` (`TestModel` / `FunctionModel`) or legacy provider mock for backward-compatible unit tests.
- [x] **AC 27.3.3 (Registered Read-Only Toolset):** Register `search_ledger`, `query_savings`, `query_cash_flow`, `query_bills`, and `query_history` on the PydanticAI `Agent[AgentContext, str]` (`retries=2`), updating `AGENT_SYSTEM_PROMPT` to guide `search_ledger` selection for item/concept/custom-window queries and bilingual synonym expansion.
- [x] **AC 27.3.4 (`ModelMessagesTypeAdapter` & Atomic Turn-Boundary `ProcessHistory`):** Serialize/deserialize session history via `ModelMessagesTypeAdapter` in `HybridAgentSessionStore` (preserving Gemini `thought_signature` parts) and implement an atomic history processor (`slice_atomic_user_turns(messages, max_user_turns=3)`) that slices strictly at `ModelRequest` boundaries containing a `UserPromptPart`, guaranteeing zero orphaned `ToolCallPart`/`ToolReturnPart` pairs (`NFR21`).
- [x] **AC 27.3.5 (Fallback Circuit Breaker Continuity):** Preserve the Fallback Circuit Breaker in `AgentService.run()`: if `agent.run()` raises `FallbackExceptionGroup`, `UnexpectedModelBehavior`, timeout, or returns blank text, log structured warning telemetry and execute the repaired deterministic query fallback.
- [x] **AC 27.3.6 (Unit Tests):** Add unit tests in `tests/services/test_agent_service_pydanticai.py` using `FunctionModel` verifying multi-step `ModelRetry` recovery, Groq `ModelHTTPError(400)` failover to backup model, atomic turn-boundary slicing with tool calls present, and `family_id=None` safety.


## Review Triage Log

| Layer | Finding | Verdict | Route | Evidence |
|---|---|---|---|---|
| edge-case-hunter / verification-gap | `get_history` runs `_bound_history(max_turns=6)` on cold DB reads of `"kind"`-tagged `ModelMessage` lists, truncating multi-step turns mid-turn | high | patch | Verified in `session_store.py:247,659-670`; patched to skip `_bound_history` when list contains `"kind"`-tagged dicts. |
| blind-hunter / edge-case-hunter / verification-gap | Mixed `"kind"` + `"role"` session history on circuit-breaker fallback causes `ModelMessagesTypeAdapter.validate_python` to fail and wipe session | high | patch | Verified in `session_store.py:630-639`; patched `_coerce_model_messages` to coerce item-by-item without wiping mixed sessions. |
| blind-hunter | `ProcessHistory(slice_atomic_user_turns)` drops oldest of 3 prior turns when 4th prompt is appended | medium | patch | Verified in `service.py:207,463`; patched `ProcessHistory` to `max_user_turns=4` (3 prior + 1 current turn). |
| blind-hunter | `_resolve_provider_api_key` compares unnormalized `effective_ai_provider`, Groq reuses non-Groq `AI_MODEL`, and `build_fallback_model` falls back to unconfigured `localhost:11434` Ollama | medium | patch | Verified in `service.py:87-91,122,182`; patched all three. |
| verification-gap / blind-hunter | Missing unit tests for `build_fallback_model()`, `tools_used`, `@clanomy_agent.tool` wrappers, multi-turn `AgentService.run()`, legacy coercion, and >6 cold DB read | medium | patch | Pre-verified by verification-gap; added 6 unit tests in `tests/services/test_agent_service_pydanticai.py`. |
| blind-hunter | `_extract_tools_used` lacks guard for malformed tool args / `RetryPromptPart` | low | defer | Verified in `service.py:311-330`; deferred to `deferred-work.md`. |
| blind-hunter | `AgentService.provider` missing on PydanticAI path | low | — | PydanticAI path uses `self.model`; legacy callers/tests pass `provider=...`. |
| blind-hunter | Custom `session_store` without `get_model_messages` drops history on PydanticAI path | low | — | All production paths use `HybridAgentSessionStore`. |
| blind-hunter | `@clanomy_agent.tool` schemas omit `Field(description=...)` | low | — | PydanticAI derives schema from type hints and docstrings. |
| blind-hunter | `ModelSettings(temperature=0.1)` set only on Groq | low | — | Specifically required by AC 27.3.2 to prevent Groq `400 tool_use_failed`. |
