---
story_id: "27.3"
epic_id: "27"
title: "PydanticAI Multi-Provider AgentService Refactor & Atomic ProcessHistory"
status: "ready-for-dev"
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
- [ ] **AC 27.3.1 (Safe `AgentContext` & Effective Tenant Resolution):** Update `AgentContext.family_id` in `src/services/agent/tools.py` to `Optional[UUID] = None` with a `effective_family_id` property (`self.family_id or self.user_id`), eliminating `ValidationError` crashes for solo/dry-run invocations.
- [ ] **AC 27.3.2 (`pydantic-ai-slim` `FallbackModel` Builder):** Implement a model resolver in `src/services/agent/service.py` constructing a `FallbackModel` ordered by `settings.LLM_PROVIDER` across available credentials (`GoogleModel`, `GroqModel` with `temperature=0.1` and `parallel_tool_calls=False`, `OpenAIChatModel`, `OllamaModel`), automatically failing over on `ModelAPIError` / `ModelHTTPError` (4xx/5xx, including Groq `400 tool_use_failed`). Allow injecting a test `Model` (`TestModel` / `FunctionModel`) or legacy provider mock for backward-compatible unit tests.
- [ ] **AC 27.3.3 (Registered Read-Only Toolset):** Register `search_ledger`, `query_savings`, `query_cash_flow`, `query_bills`, and `query_history` on the PydanticAI `Agent[AgentContext, str]` (`retries=2`), updating `AGENT_SYSTEM_PROMPT` to guide `search_ledger` selection for item/concept/custom-window queries and bilingual synonym expansion.
- [ ] **AC 27.3.4 (`ModelMessagesTypeAdapter` & Atomic Turn-Boundary `ProcessHistory`):** Serialize/deserialize session history via `ModelMessagesTypeAdapter` in `HybridAgentSessionStore` (preserving Gemini `thought_signature` parts) and implement an atomic history processor (`slice_atomic_user_turns(messages, max_user_turns=3)`) that slices strictly at `ModelRequest` boundaries containing a `UserPromptPart`, guaranteeing zero orphaned `ToolCallPart`/`ToolReturnPart` pairs (`NFR21`).
- [ ] **AC 27.3.5 (Fallback Circuit Breaker Continuity):** Preserve the Fallback Circuit Breaker in `AgentService.run()`: if `agent.run()` raises `FallbackExceptionGroup`, `UnexpectedModelBehavior`, timeout, or returns blank text, log structured warning telemetry and execute the repaired deterministic query fallback.
- [ ] **AC 27.3.6 (Unit Tests):** Add unit tests in `tests/services/test_agent_service_pydanticai.py` using `FunctionModel` verifying multi-step `ModelRetry` recovery, Groq `ModelHTTPError(400)` failover to backup model, atomic turn-boundary slicing with tool calls present, and `family_id=None` safety.
