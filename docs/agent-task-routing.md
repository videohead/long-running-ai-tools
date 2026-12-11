# Agent and Task Routing

This guide explains how a chatbot request moves through the direct chat agent,
Microsoft Agent Framework (MAF), the Task Gateway, Hatchet, and LangGraph. The
important distinction is between **reasoning/capability ownership** and
**durable execution ownership**.

## Component roles

| Component | Owns | Does not own |
| --- | --- | --- |
| Chatbot model | Conversation, deciding whether to answer or call a chatbot tool | Host filesystem, Docker, browser automation, durable retries |
| Chatbot tools | Small application-local operations and `delegateToAgentFramework` | General host/browser execution |
| MAF | Planner, tool-enabled generator, evaluator, MCP calls, step checkpoints | Queue admission and Hatchet run state |
| Task Gateway | Service authentication, subject authorization, idempotency, task mapping, status/events/trace projection | Agent reasoning or MCP execution |
| Hatchet | Durable admission, worker assignment, run/attempt state, cancellation, task logs | Planning or deciding which host/browser tools to call |
| Task Platform worker | Executes a typed workflow selected by the task contract | User authentication or chat persistence |
| LangGraph | Checkpointable graph execution for workflows that explicitly select its engine | Every durable task; it is not automatically inserted between Hatchet and MAF |

## Routing decision

```mermaid
flowchart TD
    U[Authenticated user message] --> C{Operator uses /durable?}
    C -- yes --> P[POST /platform/tasks]
    C -- no --> L[Chatbot model via LiteLLM]

    L --> D{Model can answer or use local tool?}
    D -- answer --> R[Stream direct response]
    D -- local tool --> T[Run chatbot-owned tool]
    D -- host/browser/complex work --> M[delegateToAgentFramework]

    M --> O{Configured platform operator?}
    O -- no --> LT[Legacy MAF /tasks path]
    O -- yes --> P

    P --> G[Task Gateway]
    G --> H[Hatchet run]
    H --> W{Typed workflow}
    W -- agent_v1 --> S[Worker supervises MAF /tasks]
    S -. generator langgraph_submit .-> G
    G -. langgraph_v1 child .-> H
    W -- normalize_v1 + direct --> X[Direct execution engine]
    W -- normalize_v1 + langgraph --> LG[LangGraph normalization graph]

    LT --> MAF[MAF planner → generator → evaluator]
    S --> MAF
    MAF --> MCP[Ubuntu and Browser MCP tools]
```

The selected chat model is the front-door agent. It handles normal conversation
and chatbot-local tools. It delegates only when the request needs capabilities
owned by MAF. `/durable` is an explicit operator command that bypasses model
tool selection and enters the platform path directly.

For a configured platform operator, `delegateToAgentFramework` also selects the
platform path. Other users retain the legacy MAF `/tasks` path.

## Full durable agent path (`agent_v1`)

```mermaid
sequenceDiagram
    participant UI as Chatbot
    participant MAF as MAF platform API
    participant GW as Task Gateway
    participant H as Hatchet
    participant W as Task worker
    participant TR as MAF task runner
    participant MCP as Ubuntu / Browser MCP

    UI->>MAF: POST /platform/tasks (chat_id, run_id, subject_id)
    MAF->>GW: POST /v1/tasks workflow=agent_v1
    GW->>GW: authorize + journal + idempotency lock
    GW->>H: admit typed task
    H->>W: execute agent_v1
    W->>TR: POST /tasks (authenticated subject, derived session)
    TR->>TR: resolve project profiles + retrieve scoped memory
    TR->>TR: planner
    TR->>MCP: generator tool calls as required
    TR->>TR: checkpoint working context + memory events per step
    TR->>TR: evaluator
    W->>TR: poll durable task session
    TR-->>W: status + verdict + response
    W-->>H: typed output + execution trace
    H-->>GW: authoritative terminal state
    GW-->>MAF: projected output
    MAF-->>UI: verified / partial / failed
```

Hatchet supervises MAF; it does not replace MAF. The worker submits one
idempotent MAF task and polls its durable state. The inner MAF session uses a
deterministic SHA-256-derived identifier so its `_task` checkpoints cannot race
with the outer chat session's `_platform_task` state. Retries with the same run
ID re-adopt the existing MAF task rather than repeating external side effects.

Before planning, the task runner resolves deterministic project profiles from
aliases or canonical `/opt/...` paths. Profiles provide stable identity and
operational parameters; scoped pgvector memory supplies fresh reusable facts.
The same retrieval runs before each step. See
[project-context-memory.md](project-context-memory.md).

## When LangGraph runs

LangGraph currently runs only when a typed `normalize_v1` task sets
`engine="langgraph"`. That graph trims and lowercases text and writes a
checkpoint using the request ID as its thread ID.

`agent_v1` does **not** traverse LangGraph. Its checkpoint boundaries are the
MAF task runner's persisted plan steps. However, its tool-enabled generator can
call `langgraph_submit` to create a separate, typed `langgraph_v1` child task.
That child re-enters the Gateway and Hatchet and executes an allowlisted graph.
Hatchet remains authoritative for both the parent and child runs.

```mermaid
sequenceDiagram
  participant Chat as Chat turn
  participant MAF as MAF generator
  participant GW as Task Gateway
  participant H as Hatchet
  participant LG as LangGraph worker

  Chat->>MAF: parent chat_id + run_id + MAF task_id
  MAF->>GW: langgraph_submit(graph_name, input)
  Note over MAF,GW: subject and parent lineage come from trusted execution context
  GW->>H: admit langgraph_v1 child
  H->>LG: execute allowlisted graph
  LG-->>H: output + checkpoint thread + lineage trace
  H-->>GW: terminal child state
  GW-->>MAF: child platform ID + output + error
  MAF-->>Chat: parent result references child evidence
```

The child contract persists these join keys:

- `chat_id`: originating chatbot conversation;
- `parent_run_id`: parent MAF run/correlation ID;
- `parent_task_id`: parent MAF durable task ID;
- `request_id`: deterministic LangGraph child correlation/checkpoint ID;
- Gateway `platform_task_id`;
- Hatchet workflow/task/worker IDs;
- LangGraph checkpoint thread ID.

The same keys appear in Gateway `/trace`, Hatchet structured logs, MAF
`langgraph_child_submitted` / `langgraph_child_finished` events, and the child
output trace.

Use LangGraph when the workflow itself is naturally a graph with explicit
nodes, edges, and checkpointable state. Do not add it merely because a task is
long-running; Hatchet plus MAF already provide durability for `agent_v1`.

## Extending capabilities

### Add an MCP capability to MAF

Use this for model-selected tools such as filesystem, Docker, browser, search,
or another interactive capability.

1. Deploy the MCP server with authentication and policy controls.
2. Mount/connect it in `agent-framework-service`.
3. Add its tools only to the generator agent. Planner and evaluator remain
   tool-free.
4. Add tool-result and policy tests.
5. No Task Gateway schema change is required when `agent_v1` can invoke it.

### Add a REST capability to MAF

Prefer a small typed MAF local tool when the model should decide whether and how
to call the REST API. Keep credentials in the MAF service and return bounded,
structured results. This follows the same planner/generator/evaluator path as an
MCP tool.

### Add a first-class Task Platform workflow

Use this when the operation should be admitted and scheduled independently of
MAF reasoning, or needs its own retry/concurrency policy.

1. Add a versioned/discriminated workflow input and output contract.
2. Implement a worker executor (direct code, REST client, MCP client, or
   LangGraph graph).
3. Register it with Hatchet and set timeout, retry, reassignment, and
   idempotency policy.
4. Extend Gateway projection only if the common task view cannot represent the
   output.
5. Add authorization, cancellation, failure-injection, and reassignment tests.

The decision rule is simple: **model-selected capability belongs behind MAF;
platform-scheduled operation belongs in a typed worker workflow**.

### Add another LangGraph graph

1. Define a bounded input/output shape and graph implementation under
  `task_platform/engines/`.
2. Add a stable graph name to the `langgraph_v1` contract and
  `GRAPH_REGISTRY`; never accept Python/module names from model output.
3. Preserve the common lineage fields and use the child `request_id` as the
  checkpoint thread unless the graph has a documented alternative.
4. Add direct registry, Gateway trace, cancellation, and MAF tool tests.
5. The MAF generator can then select the new graph by its allowlisted name;
  planner/evaluator remain tool-free.

## Current deployment status

- `agent_v1` is deployed in the Task Platform worker and verified end to end.
- MAF can submit authenticated, traceable `langgraph_v1` child tasks through
  `langgraph_submit`; the deployed `normalize_text` graph completed canaries
  both directly and through MAF.
- A non-mutating canary completed with Gateway status `completed` and MAF
  verdict `PASS` using `azure/openai/gpt-5.4-mini`.
- `normalize_v1` remains as the direct/LangGraph smoke and failure-injection
  workflow.
- Configured platform operators use Hatchet for explicit `/durable` requests
  and Agent Framework delegation. Non-platform users remain on legacy `/tasks`.
- The local `spark-qwen3.8-flash-next` model is operationally independent of
  the cutover and may be unavailable even when the durable path is healthy.

## Primary source files

- `chatbot/app/(chat)/api/chat/route.ts`
- `chatbot/lib/ai/tools/delegate-agent-framework.ts`
- `agent-framework-service/platform_tasks.py`
- `agent-framework-service/app.py`
- `agent-framework-service/task_runner.py`
- `task-platform/task_platform/contracts.py`
- `task-platform/task_platform/hatchet_app.py`
- `task-platform/task_platform/engines/agent_framework.py`
- `task-platform/task_platform/engines/langgraph.py`
- `task-platform/task_platform/gateway/service.py`
