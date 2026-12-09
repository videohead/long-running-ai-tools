> **Status: Partial — major components implemented; phase-level acceptance
> verification pending.** The repository contains the Session Store API and
> client, planner/generator/evaluator pipeline, ContextManager, MemoryService,
> compose wiring, and Ubuntu MCP policy-file loading. The original policy
> “config endpoint” is implemented as a read-only effective-policy endpoint,
> not an endpoint that mutates policy.

This is a large architectural redesign. I'll break it into 4 phases matching your 4 requirements:

Files to create/modify:

agent-framework-service/session_service.py, postgres_store.py, session_store_client.py — HTTP session-store API and client
agent-framework-service/context_manager.py (new) — compaction/hooks/reset
agent-framework-service/pipeline.py (new) — planner/generator/evaluator
agent-framework-service/memory_service.py (new) — memory service
agent-framework-service/app.py (modify) — wire everything together
ubuntu_mcp_server/server/main.py (modify) — load policy from config file
agent-framework-service/docker-compose.yml (modify) — add new services

Phase 4.1: Separate model loop / execution sandbox / durable session log

Extract the session log into a dedicated SessionStore API backed by the existing Postgres database, with a clean API: create, get, append, compact, reset, list
The model loop (MAF harness) becomes a stateless orchestrator that calls the session store over HTTP
The execution sandbox (ubuntu_mcp_server) stays as-is but gets a read-only
effective-policy endpoint and file-based policy loading

Phase 4.2: Split planning / generation / evaluation

Replace WORKFLOW_CONFIGS (which are just different system prompts) with a 3-stage pipeline:
Planner: produces a structured plan (JSON) — no tool access
Generator: executes the plan with tool access — bounded by the plan
Evaluator: verifies the result against the plan — read-only, no mutations
Each stage is a separate MAF agent with its own model, context, and tool set

Phase 4.3: Bake in compaction, hooks, context resets

Add a ContextManager that tracks token usage per session
Compaction: when context exceeds threshold, summarize older turns into a compact summary
Hooks: before_tool_call, after_tool_call, before_model_call, after_model_call — pluggable middleware
Context reset: explicit API endpoint to reset the agent's context while preserving the session log

Phase 4.4: Expose memory as a managed service

Stand up the agent-vector-db (pgvector) that's already deployed but blocked on an embedding model
Create a MemoryService (FastAPI) with: store, query, delete, list
Use a local embedding model (or LiteLLM's embedding endpoint) for vectorization
Any agent invocation can query memory via the MemoryService API
Implementation order: 4.1 → 4.2 → 4.3 → 4.4 (each builds on the previous)

