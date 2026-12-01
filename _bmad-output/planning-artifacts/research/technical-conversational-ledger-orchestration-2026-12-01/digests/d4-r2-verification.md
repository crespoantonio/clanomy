# Deep Recon Digest — Round 2 Verification & Tie-Breaker Pass (`d4-r2-verification`)

**Scope Covered:** Two-source cross-checks required by `selection.md` (licensing & observability pricing, multi-provider `FallbackModel` behavior on HTTP 400 errors, and `ProcessHistory` atomic tool-call boundary rules).

## Verified Findings

1. **MIT Open-Source Licensing Confirmed Across Both Framework Finalists (`verified`, two independent sources)**
   - Both `langgraph` (`github.com/langchain-ai/langgraph`, `alphabold.com`) and `pydantic-ai` (`pydantic.dev`, `vdf.ai`) are released under the **MIT License** at \$0 runtime/licensing cost for self-hosted commercial production.

2. **Optional Commercial Observability/Hosting Pricing Comparison (`verified`, two independent sources)**
   - **LangSmith / LangGraph Platform:** Developer Free tier is \$0 (1 seat, 5,000 base traces/mo, 14-day retention); Plus plan is **\$39/seat/month** (10,000 base traces included, \$2.50–\$5.00 per 1,000 overage traces), with separate compute/LSU billing for managed LangSmith Deployment (`langchain.com`, `zenml.io`, `inference.net`).
   - **Pydantic Logfire (OpenTelemetry-native, optional):** Personal Free tier is \$0 (**10 million spans/logs/month**, 30-day retention, hard cutoff preventing surprise overages); Team plan is **\$49/month** base (10M spans included, \$2/million additional spans) (`pydantic.dev`, `observabilitybrothers.com`).

3. **Tie-Breaker Verified: PydanticAI `FallbackModel` Handles Groq `400 tool_use_failed` Automatically (`verified`, two independent sources)**
   - By default, `FallbackModel` triggers failover on `ModelAPIError`, which includes **`ModelHTTPError` (HTTP 4xx/5xx responses)** (`pydantic.dev`, `krishnaik.in`). Therefore, when Groq's `llama-3.3-70b-versatile` throws HTTP `400 tool_use_failed` prior to returning a valid tool call, `FallbackModel` automatically fails over to the next configured provider (e.g., Gemini or OpenAI), raising `FallbackExceptionGroup` only if all chained providers fail.

4. **Tie-Breaker Verified: Atomic `ToolCallPart` + `ToolReturnPart` Slicing in `ProcessHistory` (`verified`, two independent sources)**
   - Naive `messages[-N:]` slicing inside a history processor can orphan a `ToolReturnPart` from its preceding `ToolCallPart`, causing LLM APIs to reject the next turn with HTTP `400` (`pydantic.dev`, `github.com/pydantic/pydantic-ai`). History processors must slice strictly at outer user-request boundaries (`ModelRequest` containing `UserPromptPart`) so tool call/return pairs remain atomic.
