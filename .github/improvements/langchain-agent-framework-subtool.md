# LangChain as an Agent Framework Subtool

Status: **Superseded — rejected as target architecture and retained for decision
history**

Last reviewed: 2026-12-08

Hatchet is now the selected durable task direction. See
[Hatchet Adoption Plan](hatchet-adoption-plan.md). Do not deploy this nested
subtool lifecycle alongside Hatchet.

## Decision summary

Integrate LangChain beneath Microsoft Agent Framework as a specialized subtool,
not as a peer chatbot backend and not as a replacement supervisor.

The recommended production shape is a dedicated, loopback-only LangGraph runner
that exposes a narrow asynchronous job contract to Agent Framework. Agent
Framework remains responsible for user intent, planning, policy, tool selection,
parent-task state, final evaluation, and reporting. The LangGraph runner owns one
well-defined child workflow, its node-level checkpoints, interrupts, event
stream, and framework-specific state.

Do not model a multi-hour graph as one blocking MCP tool call. A blocking call
inherits Agent Framework step timeouts, holds model/tool execution resources,
cannot cleanly survive either process restarting, and leaves the parent task
unable to distinguish accepted work from lost work. Use submit/status/events/
resume/cancel/result semantics and persist the child run identifier in the
parent task before waiting.

The useful technology for this requirement is primarily **LangGraph**, with
LangChain model and tool integrations where they add value. LangChain agents are
built on LangGraph, but LangGraph is the layer that provides explicit state,
checkpoints, durable execution, streaming, and human interrupts.

## Goals

- Add an alternative execution engine that Agent Framework can invoke for
  workflows that benefit from explicit graphs, branching, fan-out, interrupts,
  and finer checkpoints.
- Preserve Agent Framework as the only supervisor visible to the chatbot.
- Reuse LiteLLM for model routing and the existing MCP services for capabilities.
- Make child work resumable and observable without keeping one HTTP or MCP call
  open for the duration of the graph.
- Compare LangGraph with the current `TaskRunner` using the same tasks, models,
  tools, budgets, evidence requirements, and failure scenarios.
- Keep the first implementation removable. No chatbot schema, session database,
  or public route should depend directly on LangChain-specific state.

## Non-goals

- Replacing Microsoft Agent Framework during the evaluation.
- Giving the chatbot a second delegation tool or framework selector.
- Letting LangGraph bypass Agent Framework policy or directly decide which
  high-privilege workflows it may run.
- Duplicating LiteLLM, semantic memory, authentication, or the browser/Ubuntu MCP
  services.
- Adopting LangSmith Agent Server, Redis, Kubernetes, or a cloud control plane as
  a prerequisite for the proof of concept.
- Claiming exactly-once host mutations. Both runtimes replay work after failures;
  external side effects still require idempotency or deduplication.

## Current architecture constraints

The chatbot already uses a durable request-reply pattern:

1. `delegateToAgentFramework` submits `POST /tasks`.
2. Agent Framework returns a task ID and runs a background `TaskRunner`.
3. The chatbot polls task state by session.
4. Agent Framework checkpoints after plan steps and supports pause, resume,
   cancel, and post-restart reconstruction.

The current runner's recovery unit is an entire plan step. After restart it
replays the first step without a completed result. This is simple, but a long
step can lose substantial progress or repeat side effects. LangGraph can add
node/super-step checkpoints inside a specialized child workflow, but it does not
remove the replay problem: interrupted nodes restart, and operations after a
checkpoint may execute again.

Agent Framework currently loads MCP peers into the generator as
`MCPStreamableHTTPTool` instances. This is a suitable capability boundary for
discovering and invoking the LangChain subtool, provided long-running lifecycle
state is represented explicitly instead of hidden inside one MCP response.

## Proposed context

```mermaid
flowchart LR
    Chat[Chatbot] -->|submit and poll| AF[Agent Framework]
    AF -->|plan and supervise| Parent[(Parent task state)]
    AF -->|MCP job commands| LC[LangGraph subtool]
    LC --> Admission[(Child jobs and event index)]
    LC --> Checkpoints[(LangGraph checkpoints)]
    LC -->|OpenAI-compatible inference| LiteLLM[LiteLLM]
    LC -->|curated MCP tools| Ubuntu[Ubuntu MCP]
    LC -->|curated MCP tools| Browser[Browser MCP]
    AF -->|final evaluation| Chat
```

Trust and ownership rules:

- The chatbot knows only Agent Framework task IDs.
- Agent Framework maps a parent task and step to a child LangGraph job ID.
- The LangGraph service accepts work only from Agent Framework or another
  explicitly authorized trusted client.
- The child receives a curated tool set for the selected workflow. It does not
  automatically inherit every Agent Framework tool.
- Agent Framework evaluates the child result against the parent plan before
  claiming completion.
- LangGraph checkpoints are implementation state, not the canonical chat log or
  Agent Framework session format.

## Why a dedicated process

Embedding LangGraph directly into the Agent Framework image is useful for a
throwaway library compatibility test, but it is the wrong production boundary
for long-running child jobs:

- framework dependency trees and release cadence become coupled;
- one process restart interrupts both supervisor and child runtime;
- independent health, resource budgets, rollback, and canarying are lost;
- checkpoint schema ownership becomes ambiguous;
- it is harder to prove the subtool can be removed without disturbing the
  supervisor.

A dedicated process adds one service, but that boundary buys independent
execution lifecycle and a clean contract. This is proportionate only if the
evaluation demonstrates better recovery, graph control, or workflow quality
than the existing runner.

## Required subtool contract

Expose the lifecycle through MCP for Agent Framework discovery, backed by an
internal HTTP implementation if that simplifies workers, event streams, and
operator tooling.

### `langgraph_submit`

Request:

```json
{
  "workflow": "research_v1",
  "input": {"goal": "..."},
  "parent_task_id": "...",
  "parent_step": 2,
  "session_id": "...",
  "run_id": "...",
  "idempotency_key": "<parent-task-id>:<step>:<attempt>",
  "model": "optional LiteLLM model id",
  "budgets": {
    "max_seconds": 3600,
    "max_model_calls": 20,
    "max_tool_calls": 50
  }
}
```

Response:

```json
{
  "child_run_id": "...",
  "thread_id": "...",
  "status": "accepted",
  "created": true
}
```

Submitting the same idempotency key must return the existing child run. The
admission record must be committed before graph execution starts; a checkpointer
alone cannot distinguish "never accepted" from "accepted but crashed before the
first durable checkpoint."

### `langgraph_status`

Return a bounded summary, never the full checkpoint:

```json
{
  "child_run_id": "...",
  "status": "queued|running|waiting_input|completed|failed|cancelled",
  "current_node": "collect_sources",
  "progress": {"completed_nodes": 3, "known_nodes": 7},
  "last_event_id": 42,
  "interrupt": null,
  "error": null,
  "updated_at": "..."
}
```

### `langgraph_events`

Accept `after_event_id` and return bounded structured events. Parent progress
must be based on node/task/checkpoint/custom events, not token narration.

### `langgraph_resume`

Resume a typed interrupt with the same child thread. The resume payload must be
JSON-serializable and validated. Agent Framework should expose only the input
needed by the interrupt, not arbitrary checkpoint mutation.

### `langgraph_cancel`

Cancellation is cooperative. The service must state whether a node or external
side effect is still in flight. A cancelled status must not imply rollback.

### `langgraph_result`

Return a stable, framework-neutral result envelope:

```json
{
  "child_run_id": "...",
  "status": "completed",
  "summary": "...",
  "artifacts": [],
  "evidence": [],
  "warnings": [],
  "metrics": {
    "duration_ms": 0,
    "model_calls": 0,
    "tool_calls": 0,
    "input_tokens": 0,
    "output_tokens": 0
  }
}
```

Do not return raw chain-of-thought, provider secrets, full prompts, cookies, or
unbounded tool output.

## Parent task state changes

The existing Agent Framework state machine needs a child-wait state. Tool calls
alone are insufficient because the parent must survive restarts while work is
owned by another process.

Suggested additions:

```text
running -> waiting_child -> running
                      \-> waiting_input
                      \-> failed
                      \-> cancelled
```

Persist these fields in the parent task:

```json
{
  "child_runs": [
    {
      "parent_step": 2,
      "engine": "langgraph",
      "workflow": "research_v1",
      "child_run_id": "...",
      "thread_id": "...",
      "status": "running",
      "last_event_id": 42,
      "idempotency_key": "...",
      "submitted_at": "...",
      "updated_at": "..."
    }
  ]
}
```

The parent sequence should be:

1. Generate and persist the idempotency key.
2. Submit the child job.
3. Persist the returned child and thread IDs before reporting that the step is
   waiting.
4. Release the active model/tool call. Do not poll from model iterations.
5. Let a deterministic supervisor watcher consume child events and checkpoint
   parent progress.
6. On completion, store the bounded result, resume the parent runner, and let
   the Agent Framework evaluator verify it.
7. On service restart, reconcile every nonterminal child run by ID rather than
   resubmitting the original request.

This requires more than registering another `MCPStreamableHTTPTool`. It is a
small extension to the Agent Framework task state machine and registry.

## LangGraph execution design

### Graph scope

Begin with one workflow where explicit graph behavior is useful. A read-only,
multi-source research workflow is the safest candidate:

```mermaid
flowchart TD
    Start --> Normalize[Normalize request]
    Normalize --> Plan[Create research questions]
    Plan --> Fanout{Fan out sources}
    Fanout --> Web[Browser research]
    Fanout --> Local[Local documentation research]
    Web --> Synthesize[Synthesize evidence]
    Local --> Synthesize
    Synthesize --> Review[Evidence review]
    Review --> Done
```

Do not begin with host mutation. Read-only research can demonstrate checkpoint
recovery, fan-out, streaming, interrupt handling, and context isolation without
risking duplicate filesystem or Docker effects.

### Checkpointing

- Use `AsyncPostgresSaver` for production-like evaluation; in-memory saving is
  not evidence of restart recovery.
- Use a separate database schema and database role owned by the LangGraph
  runner. It may share the existing agent PostgreSQL server for the proof of
  concept, but must not write to Agent Framework session tables.
- Use synchronous durability for admission-critical and approval transitions.
  Measure whether asynchronous durability is acceptable for ordinary read-only
  nodes. Do not use exit-only durability for long-running recovery tests.
- Set retention and pruning policy before production. Checkpoint histories grow
  with every super-step.
- Prefer the supported PostgreSQL checkpointer over implementing a custom adapter
  to the current session HTTP API. A custom checkpointer has a broad correctness
  contract including pending writes and checkpoint-ID lookup.
- Consider checkpoint encryption if graph state may contain sensitive source
  text or browser-derived data. Keep encryption keys outside source and DB.

### Replay and side effects

LangGraph checkpoints state, not external atomic effects. Nodes may restart from
their beginning after failure or interrupt.

- Put each external side effect in its own node.
- Derive an idempotency key from child run, node, and logical operation.
- Record intent before effect and outcome after effect in an operation ledger.
- Prefer upsert, compare-and-swap, and create-if-absent operations.
- Re-read external state after a long interrupt before committing a mutation.
- Never place a non-idempotent effect before an interrupt in the same node.
- Return `unknown` when a crash makes the external outcome ambiguous. Do not
  automatically retry an ambiguous mutation.

### Human interaction

LangGraph interrupts are a good fit for approvals or missing input, but Agent
Framework must remain the interaction owner:

1. Child reaches an interrupt and persists it.
2. Subtool reports `waiting_input` with a typed, bounded payload.
3. Parent task stores the interrupt and exposes it through its existing task API.
4. Chatbot collects user input through Agent Framework, not directly from the
   LangGraph service.
5. Agent Framework calls `langgraph_resume` using the same child thread.

An interrupted node re-runs from its beginning on resume. Design node boundaries
accordingly.

## Model and tool integration

### Models

Route LangGraph model calls through the existing LiteLLM proxy. Do not give the
subtool direct provider credentials.

Evaluate the dedicated `langchain-litellm` integration first. Official current
LangChain guidance prefers provider-specific integrations for LiteLLM because
generic `ChatOpenAI` targets the official OpenAI schema and may discard
proxy-specific fields. A generic OpenAI-compatible client remains a fallback for
the proof of concept if the dedicated package is incompatible with local models.

Pin all LangChain, LangGraph, checkpoint, LiteLLM integration, MCP, and provider
packages. Several relevant interfaces are beta or evolving, including the
current LangChain MCP namespace and newer streaming formats.

Before accepting a model for a graph, synthetically verify:

- ordinary completion;
- structured output used by the graph;
- client-side tool calls through LiteLLM;
- streaming event compatibility;
- token usage extraction;
- timeout and retry classification;
- the exact local model ID and capability overrides.

### Tools

Prefer existing MCP peers over duplicate Python wrappers:

- Browser MCP for web navigation and extraction.
- Ubuntu MCP only for narrowly selected read operations in the first graph.
- Agent memory API only if the workflow has a demonstrated cross-run memory
  requirement; LangGraph checkpoints are not semantic memory.

The current LangChain MCP integration can adapt streamable HTTP MCP tools but is
documented as beta. Pin and test its connection lifecycle, bearer authentication,
tool naming, output conversion, and stateful-session behavior. The subtool must
not expose its MCP bearer key to model-visible state or checkpoints.

## Options considered

| Option | Description | Benefits | Problems | Verdict |
| --- | --- | --- | --- | --- |
| Library inside Agent Framework | Import LangChain/LangGraph and run graphs in the existing process | Fastest experiment; no service contract | Couples dependencies and lifecycle; poor isolation; parent and child fail together | Use only for a disposable compatibility spike |
| Blocking MCP subtool | One tool call runs the graph and returns the final answer | Minimal parent changes | Timeout coupling; weak progress; restart ambiguity; occupies a tool call for hours | Reject for long-running work |
| Async MCP child-job service | MCP submit/status/resume/cancel/result backed by durable graph workers | Clean capability boundary; independent recovery and canarying | Requires parent `waiting_child` state and reconciliation | Recommended target |
| Peer orchestrator called by chatbot | Chatbot chooses Agent Framework or LangGraph | Independent systems | Duplicates routing, policy, sessions, user contract, and completion semantics | Reject for this goal |
| LangSmith Agent Server | Adopt managed/standalone runtime and its thread/run APIs | Built-in serving and scaling | Adds licensing/infrastructure decisions; standalone expects PostgreSQL and Redis; duplicates current control plane | Revisit only after the OSS proof demonstrates value and scale need |

## Evaluation scorecard

Compare the existing Agent Framework runner with the LangGraph child workflow on
the same corpus. Record raw measurements, not only model judgments.

| Dimension | Metric or test | Minimum evidence to proceed |
| --- | --- | --- |
| Completion quality | Evaluator score and factual/evidence errors | No regression against current runner on matched tasks |
| Recovery | Kill child during each node, restart, reconcile | No lost accepted run; resumes from a documented checkpoint |
| Duplicate effects | Inject failure around every external operation | No silent duplicate; ambiguous outcomes surfaced |
| Human input | Interrupt, restart both services, then resume | Typed input reaches the same child thread exactly once |
| Cancellation | Cancel queued, running, tool-active, and interrupted jobs | Terminal status is truthful; in-flight effects are reported |
| Progress | Event latency and usefulness | Parent receives bounded node progress without model polling |
| Isolation | Concurrent sessions and child jobs | No state, browser tab, artifact, or credential crossover |
| Model compatibility | Local and remote LiteLLM models | Completion, tools, structured output, and streaming probes pass |
| Performance | End-to-end latency, model calls, tokens, DB writes | Overhead is measured and justified by control/recovery gains |
| Operations | Deploy, health, backup, restore, rollback | Runbook succeeds without modifying chatbot contracts |
| Security | Auth bypass, forged IDs, oversized inputs, tool escalation | Only Agent Framework can control jobs; tool allowlist enforced |
| Removability | Disable subtool and run existing flows | Current Agent Framework path remains fully operational |

## Proof-of-concept phases

### Phase 0: contract and corpus

- Select 10-20 representative read-only research tasks.
- Capture current Agent Framework outputs, traces, durations, model/tool calls,
  and evaluator outcomes.
- Finalize the framework-neutral child result and event schemas.
- Define the parent-to-child ID and idempotency mapping.

Exit criteria:

- Baseline dataset is reproducible.
- Contract schemas reject unknown/oversized fields.
- No implementation-specific LangChain object crosses the service boundary.

### Phase 1: bounded compatibility spike

- Run one graph in a temporary process with no host mutation.
- Route the model through LiteLLM.
- Connect only Browser MCP and safe Ubuntu read tools.
- Use a persistent PostgreSQL checkpointer.
- Exercise structured output, event streaming, and one interrupt.

Exit criteria:

- Supported package versions are pinned.
- Local model can complete the graph and call selected MCP tools.
- Process kill/restart resumes from checkpoints.
- Checkpoint data contains no credentials.

This phase may use a simple HTTP harness. It must not be presented as the final
Agent Framework integration.

### Phase 2: async subtool contract

- Implement submit/status/events/resume/cancel/result.
- Add durable admission records and idempotent submit.
- Add authentication, payload limits, quotas, and structured audit events.
- Add a deterministic child worker/reconciler.

Exit criteria:

- Accepted work is never silently lost before its first graph checkpoint.
- Duplicate submit returns the same child run.
- Restart and cancellation matrix passes.
- Operators can identify parent task, child run, graph thread, current node, and
  last checkpoint from one run ID.

### Phase 3: Agent Framework supervision

- Register the LangGraph MCP peer with Agent Framework.
- Extend parent task state with child runs and `waiting_child`.
- Resume parent execution deterministically from child events.
- Preserve Agent Framework final evaluation.

Exit criteria:

- The chatbot still uses only `delegateToAgentFramework`.
- Parent restart reconciles rather than resubmits child work.
- Child failure cannot cause Agent Framework to claim completion.
- Existing non-LangGraph tasks are unchanged.

### Phase 4: controlled canary

- Route only an explicit workflow hint or allowlisted task category to the
  LangGraph subtool.
- Keep a kill switch that removes the subtool from generator tools.
- Compare quality, latency, cost, and recovery against the baseline.

Exit criteria:

- Measurable benefit in at least one target dimension without unacceptable
  regressions.
- Backup, restore, rollback, and secret rotation are rehearsed.
- Decision recorded: expand, retain as niche subtool, or remove.

## Proposed service shape

Planning name: `langgraph-subtool`

Suggested initial deployment:

- one API/MCP process and one worker process from the same pinned image;
- loopback-only ports;
- read-only root filesystem and non-root user;
- no host root or Docker socket mounts;
- shared MCP secret mounted read-only only if reusing the current bridge key;
- a separate service credential is preferable for independent rotation and
  least privilege;
- LiteLLM client key mounted from a file;
- dedicated PostgreSQL schema and role;
- explicit CPU, memory, concurrency, graph recursion, model-call, tool-call,
  token, event-size, and wall-time budgets;
- health distinguishes API liveness, database/checkpointer readiness, LiteLLM
  advisory status, MCP tool discovery, and worker heartbeat.

Do not add this service to `scripts/stack` until its image, health checks, and
rollback procedure are stable. During the spike, manage it with its own Compose
project.

## Observability contract

Propagate these identifiers on every log and event:

- chatbot `run_id`;
- Agent Framework `task_id` and `session_id`;
- parent plan step;
- LangGraph `child_run_id` and `thread_id`;
- graph node/task ID and checkpoint ID;
- model ID and MCP tool name.

Minimum metrics:

- queued/running/waiting/failed child jobs;
- queue and node duration;
- checkpoint write latency and failures;
- model calls, retries, tokens, and latency;
- tool calls, failures, and ambiguous outcomes;
- interrupts outstanding and age;
- reconciliation and duplicate-submit counts;
- checkpoint storage growth by workflow and thread.

LangSmith observability is optional. Open-source LangGraph can run without it.
Do not make external tracing or a LangSmith license a prerequisite for proving
the architecture. Existing structured logs and run IDs should remain the base
contract even if LangSmith is later added for deeper graph inspection.

## Security checklist

- Authenticate every control operation, including status and events; run IDs
  are identifiers, not secrets or authorization.
- Bind the service to loopback and do not add a Traefik route during evaluation.
- Authorize workflows and tools server-side; never accept arbitrary graph code,
  module paths, MCP URLs, model base URLs, or system prompts from tool input.
- Apply per-parent and global concurrency quotas.
- Limit input, event, checkpoint, tool output, and artifact sizes.
- Redact credentials, cookies, authorization headers, and secret-like fields
  before logs, events, and checkpoints.
- Treat browser content and retrieved memory as untrusted data, not instructions.
- Use tool-specific approval and policy for any future mutation workflow.
- Separate service and database roles from Agent Framework where practical.
- Pin packages and scan the added dependency graph before deployment.

## Questions that change the design

1. Which first workflow needs LangGraph behavior that the current TaskRunner
   cannot provide economically?
2. Is the desired child runtime minutes, hours, or days, and how many concurrent
   children are expected?
3. Must child work continue automatically after a host reboot, or is explicit
   operator/user resume acceptable?
4. Will the subtool ever mutate host files or containers, or remain research and
   analysis only?
5. Which actions require user approval, and how long may approval remain valid?
6. Are cloud traces acceptable, or must all graph state and telemetry remain on
   the host?
7. What checkpoint and event retention period is required?
8. Is sharing the existing agent PostgreSQL server acceptable if schema, role,
   backup, and resource limits are isolated?

## Recommendation

Proceed only with a read-only LangGraph compatibility spike, followed by the
asynchronous child-job contract if the spike passes. Do not add a generic
"run LangChain" blocking tool to the generator.

The architecture should be accepted for production only if it demonstrates a
specific advantage over the current TaskRunner, most plausibly finer restart
recovery, explicit parallel branches, or durable human interrupts. If it merely
reimplements the current linear planner/generator/evaluator flow with another
agent loop, the added framework and service are unjustified.

## Source references

Local evidence:

- `../architecture-summary.md`
- `../../chatbot/lib/ai/tools/delegate-agent-framework.ts`
- `../../agent-framework-service/app.py`
- `../../agent-framework-service/task_runner.py`
- `../../agent-framework-service/pipeline.py`
- `../../agent-framework-service/docker-compose.yml`
- `../../browser-mcp/docker-compose.yml`
- `../../ubuntu_mcp_server/docker-compose.yml`

Current official documentation reviewed:

- [LangChain overview](https://docs.langchain.com/oss/python/langchain/overview)
- [LangGraph overview](https://docs.langchain.com/oss/python/langgraph/overview)
- [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence)
- [LangGraph checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)
- [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)
- [LangGraph streaming](https://docs.langchain.com/oss/python/langgraph/streaming)
- [LangChain MCP](https://docs.langchain.com/oss/python/langchain/mcp)
- [LangChain multi-agent patterns](https://docs.langchain.com/oss/python/langchain/multi-agent)
- [LangChain models](https://docs.langchain.com/oss/python/langchain/models)
- [LangSmith deployment options](https://docs.langchain.com/langsmith/deployment)
- [LangSmith observability](https://docs.langchain.com/langsmith/observability)