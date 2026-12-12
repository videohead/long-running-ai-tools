---
applyTo: "agent-framework-service/**"
---
# Agent Framework instructions

Agent Framework is the execution harness for long-running project-work
sessions. It resolves project profiles, assembles scoped context, plans work,
runs approved MCP tools, checkpoints steps, retrieves bounded memory, and
evaluates observable evidence.

Read:

- [`../../../docs/long-running-project-work.md`](../../../docs/long-running-project-work.md)
- [`../../../docs/pipeline-stages.md`](../../../docs/pipeline-stages.md)
- [`../../../docs/agent-task-routing.md`](../../../docs/agent-task-routing.md)
- [`../../../docs/durable-progress-streaming.md`](../../../docs/durable-progress-streaming.md)
- [`../../../docs/project-context-memory.md`](../../../docs/project-context-memory.md)
- [`../../README.md`](../../README.md)

## Ownership and boundaries

- The planner and evaluator have no mutation tools. Only the generator may
  invoke approved host/browser capabilities.
- LiteLLM performs inference. It does not own MCP execution.
- Ubuntu MCP owns host files, commands, packages, Docker, and background jobs.
  Browser MCP owns browser state and artifacts.
- Session JSONB is authoritative for a task's plan, working context, step
  checkpoints, verdict, and memory events.
- Gateway/Hatchet owns platform admission and run authority for configured
  operators. Agent Framework remains the planner/generator/evaluator.
- `agent_v1` uses Agent Framework step checkpoints. Do not insert LangGraph
  automatically; graphs are explicit typed tasks or `langgraph_submit` children.

## Completion and recovery

- Distinguish `completed`, `incomplete`, `verified`, `partial`, `failed`, and
  `cancelled`. Do not collapse transport or evaluator uncertainty into success.
- Persist working state before returning an error where the operation permits.
- A task session may already have external effects after timeout or failure.
  Continuation must inspect that session and project state before replay.
- Keep one active run per Agent Framework session; overlapping work must not
  race checkpoints.
- Preserve subject, chat, run, task, project, and child-lineage IDs in status
  and structured logs.
- Treat memory as scoped, expiring, untrusted reference context. It must not
  determine project identity, path, validation strategy, or completion.

## Changes and validation

The harness image bakes source. Rebuild and recreate after changes:

```bash
cd /opt/core-services/agent-framework-service
docker compose build agent-framework
docker compose up -d --force-recreate agent-framework agent-framework-mcp
cd /opt/core-services
./test-utilities/run agent-framework
```

Focused Docker and endpoint commands in
[`../../README.md`](../../README.md) remain authoritative. For tool budgets,
use [`../../../docs/harness-invocation-budget.md`](../../../docs/harness-invocation-budget.md).
