# Core Services documentation

The platform's purpose is to support **long-running chat sessions that
implement and verify project work**. A useful project chat preserves identity
and task state, performs bounded tool work, records evidence, and supports
continuation after an interruption. HTTP success or model prose alone is not
completion.

Cross-cutting docs for the agent platform live here — these span multiple
services (MAF/agent-framework, LiteLLM, the MCP mesh), so they are
not owned by any single service directory.

| Doc | Subject |
|---|---|
| [long-running-project-work.md](long-running-project-work.md) | Canonical session lifecycle, durability levels, request contract, state ownership, and completion evidence |
| [new-architecture.md](new-architecture.md) | Current component architecture, session durability model, deployed state, security boundaries, and completion observability |
| [agent-api-client-contract.md](agent-api-client-contract.md) | The shared HTTP contract for external chat-capable clients (songbrain, brains via controlbrain, VSCode): auth, endpoints, request/event shapes, adapter pattern, and client sequencing |
| [tool-chain-logging.md](tool-chain-logging.md) | Where each service's logs live, the real log-event names per hop, failure signatures, and how to trace one delegated call end to end |
| [provisioning-chatbot-users.md](provisioning-chatbot-users.md) | Why a new chatbot user needs matching rows in TWO databases (auth + app) with the same id, the broken `/api/register`, the working provisioning recipe, and the not-yet-built single create-account path and per-user tool auth |
| [agent-task-routing.md](agent-task-routing.md) | Direct chat vs MAF routing, Hatchet ownership, the LangGraph boundary, and MCP/REST workflow extension rules |
| [langgraph-capabilities-and-extension.md](langgraph-capabilities-and-extension.md) | What LangGraph graphs exist today (`normalize_text`, `retrieval_answer`), how AF delegates via `langgraph_submit` without burning tokens, the missing web-search/scrape/STAIR gaps, and the step-by-step checklist for authoring a new graph |
| [structured-task-cookbook.md](structured-task-cookbook.md) | Copy-paste project tags, durable requests, Task Gateway JSON, LangGraph calls, inspection commands, and graph authoring checklist |
| [project-context-memory.md](project-context-memory.md) | Deterministic project profiles, durable task context, scoped pgvector memory, freshness/purge policy, and trace fields |
| [dependencies.md](dependencies.md) | Service dependency graph, startup order, and container states across the stack |
| [model-probe.md](model-probe.md) | Model capability probing (the chatbot's `/api/models/probe` route + `lib/ai/model-probe.ts`) |
| [harness-invocation-budget.md](harness-invocation-budget.md) | The two MAF budgets (outer loop vs inner tool-call roundtrips), the "function invocation limit" failure, and the runbook for tuning `HARNESS_MAX_FUNCTION_ITERATIONS` |
| [pipeline-stages.md](pipeline-stages.md) | The MAF pipeline stages (intake triage + estimator, then planner / generator / evaluator): roles, tool access, budgets, per-step prompt composition, stage isolation, and tuning knobs |
| [durable-progress-streaming.md](durable-progress-streaming.md) | **Why the UI goes "sleepy" during durable handoffs.** The two progress channels, five structural reasons the silence persists, and the architectural decisions D1–D5. **D1 (browser-owned progress channel via `/api/tasks/progress`), D2 (per-task identity), D3 (`/durable` fire-and-reply), and D4 (heartbeat + silence hints) shipped 2026-12-12; D5 (streamed reports) remains open** |
| [timeouts-and-timers.md](timeouts-and-timers.md) | Every timeout, poll interval, and TTL across the stack (harness, chatbot delegate, MCP mesh, LiteLLM, compose healthchecks), the firing-order table for nested budgets, and the "which layer timed out" runbook |
| [summary-and-marketing.md](summary-and-marketing.md) | Project-facing narrative for Long Running AI Tools: product positioning, persistent-project model, multi-pass execution story, harness/orchestration boundaries, verification messaging, demonstrations, and suggested website/README structure. Claims that are aspirational are labeled as such in the document |

Service-scoped docs stay with their service: chatbot keeps `README.md`,
`DEPLOYMENT.md`, `docs/operations.md`; agent-framework keeps `README.md` /
`AGENTS.md`; etc.

Completed cross-cutting decisions live under [decisions/](decisions/), and
bounded execution evidence lives under [task-logs/](task-logs/). These records
are historical context; they do not become active backlog items in
`.github/improvements`.

Documentation authority, in order: implementation and Compose manifests,
service README and operations docs, current cross-cutting docs, then historical
material under `../.github/improvements`, `decisions/`, and `task-logs/`.
Runtime health must be verified separately from repository intent.
