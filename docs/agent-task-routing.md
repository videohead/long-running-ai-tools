# Agent and Task Routing

This guide explains how a chatbot request moves through the direct chat agent,
Microsoft Agent Framework (MAF), the Task Gateway, Hatchet, and LangGraph. The
important distinction is between **reasoning/capability ownership** and
**durable execution ownership**.

Read this after
[long-running-project-work.md](long-running-project-work.md), which defines
the user-facing purpose: a chat session is the durable workspace for
implementing and validating project work.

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

    P --> INTAKE[Intake pipeline: triage → planner → estimator]
    INTAKE --> CONFIRM{Vague decompose ask?}
    CONFIRM -- yes --> CB[Return awaiting_confirmation with scoping question + breakdown]
    CONFIRM -- no --> ROUTE{Plan shape}
    ROUTE -- single step --> MONO[One monolithic agent_v1 task]
    ROUTE -- multi-step --> FAN[Fan out: one Hatchet child task per step]

    MONO --> G[Task Gateway]
    FAN --> G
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

## Intake and orchestration on the platform path

`POST /platform/tasks` returns `202` immediately (a `routing` placeholder) and
runs an **intake pipeline** in the background before committing any durable run:

1. **Triage** classifies the request (answer / atomic / decompose) and rates its
   clarity. A `decompose` verdict with non-high clarity and a confirm question
   short-circuits to `awaiting_confirmation` — the scoping question and a
   suggested step breakdown go back to the caller, and no gateway run is burned.
   This turns a vague, too-big ask into a clarification instead of a stall.
2. **Planner** authors a real multi-step plan (replacing the old hardcoded
   single-step stub).
3. **Estimator** forecasts the plan's duration / token cost / overrun risk and
   attaches it to the task's `estimate` field, so the caller sees the cost up
   front.

Routing then follows the plan shape:

- A **single-step plan** runs as one monolithic `agent_v1` task (the legacy
  shape), avoiding a wasteful child-task round-trip for a one-action ask.
- A **multi-step plan is orchestrated**: the plan is written to PG/vector as a
  durable write-methodology document (`plan_doc_id`), then each step is
  submitted as its own Hatchet `agent_v1` child task with a self-contained,
  human-readable step message ("complete ONLY step N"). Hatchet shows N
  individually tracked, retryable, timeout-scoped tasks with readable labels
  (objective · step · model) instead of one opaque 600s monolith. The parent
  polls each child and folds their verdicts (FAIL > PARTIAL > PASS) into its own
  progress and final verdict. A step-child's message opens
  `## Original objective`, which suppresses further fan-out so children never
  spawn grandchildren.

Set `PLATFORM_ORCHESTRATION=off` to force the monolithic path, or
`PLATFORM_CONFIRM_BACK=0` to disable the confirm-back gate.

For a configured platform operator, `delegateToAgentFramework` also selects the
platform path. Other users retain the legacy MAF `/tasks` path.

Both destinations use the same stage contract: the planner and evaluator are
tool-free, and only the generator can execute project tools. Direct `/chat`
and `/route` calls run one pipeline cycle; durable `/tasks` work executes the
generator one plan step at a time with a checkpoint after each step. Details are
in [pipeline-stages.md](pipeline-stages.md).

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
    TR->>TR: tool-free planner
    loop one checkpointed plan step
        TR->>MCP: generator tools for current step
        TR->>TR: checkpoint result + working context + memory events
    end
    TR->>TR: tool-free evaluator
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

LangGraph runs when a typed task explicitly selects it. The canonical
allowlisted route is `workflow="langgraph_v1"`, `engine="langgraph"`, plus a
registered `graph_name`. The retained `normalize_v1` smoke path can also set
`engine="langgraph"` for direct-versus-graph comparison. `normalize_text` trims
and lowercases text. `retrieval_answer` performs bounded scoped-memory
retrieval, deterministic deduplication/reranking, and evidence-sufficiency
assessment. Both write checkpoints using the request ID as their thread ID.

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

### Calling registered graphs

The deployed graphs are `normalize_text` and `retrieval_answer`. A direct typed
normalization request uses:

```json
{
  "idempotency_key": "normalize-example-1",
  "task": {
   "request_id": "normalize-example-1",
   "message": "  Normalize Me  ",
   "workflow": "langgraph_v1",
   "graph_name": "normalize_text",
   "engine": "langgraph",
   "subject_id": "USER_ID",
   "chat_id": "CHAT_ID",
   "parent_run_id": "PARENT_RUN_ID",
   "parent_task_id": "PARENT_TASK_ID"
  }
}
```

Submit that JSON to `POST /v1/tasks` on the Task Gateway with the trusted
actor/subject headers. The output returns `engine: "langgraph"`, the normalized
text, and `checkpoint_thread_id` equal to `request_id`.

Inside an authenticated `agent_v1` generator run, the model can instead call:

```text
langgraph_submit(graph_name="normalize_text", input_text="  Normalize Me  ")
```

That tool derives a deterministic child request ID, copies trusted
`subject_id`, `chat_id`, parent run, and parent MAF task lineage, submits a
`langgraph_v1` child through Gateway/Hatchet, polls it, and returns bounded JSON
evidence. It is unavailable outside a platform-task lineage.

For scoped retrieval, the generator calls:

```text
langgraph_submit(
  graph_name="retrieval_answer",
  input_text="How is this project validated?",
  project_id="audiobrain"
)
```

The tool converts `project_id` to a typed project retrieval scope. The graph
returns evidence, query refinements, sufficiency, and gaps; it deliberately does
not generate the final answer or call another model. The MAF generator
synthesizes from that package and must not present an incomplete package as
conclusive.

### Authoring another graph

Graphs are code allowlists today, not runtime YAML/configuration. To add one:

1. Define a typed graph state and node functions in
  `task_platform/engines/langgraph.py` (or a focused imported module).
2. Implement an engine class whose `execute()` compiles a `StateGraph` with
  `AsyncPostgresSaver`, invokes it with `thread_id=request.request_id`, and
  returns a `SmokeTaskOutput` plus lineage trace.
3. Register the name in `GRAPH_REGISTRY`.
4. Add the name to `GraphName` in `contracts.py`; this enum is the API allowlist
  and rejects unknown names before admission.
5. Add engine, contract, Gateway idempotency, checkpoint, lineage, cancellation,
  and failure tests. Update `langgraph_submit` documentation if the graph is
  model-callable.
6. Rebuild/recreate Task Platform worker and Gateway with both
  `compose.yaml` and `compose.ports.yaml`.

Do not let a caller supply arbitrary Python modules, graph source, or node names.
The registry and typed contract are the security boundary.

For copy-paste requests and inspection commands, see
[structured-task-cookbook.md](structured-task-cookbook.md).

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
  `langgraph_submit`; `normalize_text` has completed canaries both directly and
  through MAF. `retrieval_answer` is the first scoped evidence graph.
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
