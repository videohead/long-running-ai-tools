# Platform documentation

Cross-cutting docs for the agent platform live here — these span multiple
services (MAF/agent-framework, LiteLLM, the MCP mesh), so they are
not owned by any single service directory.

| Doc | Subject |
|---|---|
| [new-architecture.md](new-architecture.md) | Target vs current architecture, the client-access decision, MAF HTTP API reference, blockers, MCP bridge key runbook |
| [tool-chain-logging.md](tool-chain-logging.md) | Where each service's logs live, the real log-event names per hop, failure signatures, and how to trace one delegated call end to end |
| [agent-task-routing.md](agent-task-routing.md) | Direct chat vs MAF routing, Hatchet ownership, the LangGraph boundary, and MCP/REST workflow extension rules |
| [structured-task-cookbook.md](structured-task-cookbook.md) | Copy-paste project tags, durable requests, Task Gateway JSON, LangGraph calls, inspection commands, and graph authoring checklist |
| [project-context-memory.md](project-context-memory.md) | Deterministic project profiles, durable task context, scoped pgvector memory, freshness/purge policy, and trace fields |
| [dependencies.md](dependencies.md) | Service dependency graph, startup order, and container states across the stack |
| [model-probe.md](model-probe.md) | Model capability probing (the chatbot's `/api/models/probe` route + `lib/ai/model-probe.ts`) |
| [harness-invocation-budget.md](harness-invocation-budget.md) | The two MAF budgets (outer loop vs inner tool-call roundtrips), the "function invocation limit" failure, and the runbook for tuning `HARNESS_MAX_FUNCTION_ITERATIONS` |

Service-scoped docs stay with their service: chatbot keeps `README.md`,
`DEPLOYMENT.md`, `docs/operations.md`; agent-framework keeps `README.md` /
`AGENTS.md`; etc.
