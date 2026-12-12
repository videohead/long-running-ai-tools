# Structured task cookbook

Use this page as the copy-paste reference for frequent project work and explicit
LangGraph tasks. Architecture and ownership details remain in
[agent-task-routing.md](agent-task-routing.md); context and memory policy remain
in [project-context-memory.md](project-context-memory.md).

Every example is meant to create a long-running implementation session with
explicit scope, checkpointing, and verifiable acceptance criteria—not merely a
one-turn chat response.

## Project tags

| Tag | Canonical root | Runtime / validation strategy |
| --- | --- | --- |
| `@audiobrain` | `/opt/dev-projects/audiobrain` | Node 22 build stage, nginx runtime; validate with project `start.sh` / Compose build |
| `@videobrain` | `/opt/dev-projects/videobrain` | Multi-service Compose; requires sibling `controlbrain` |
| `@controlbrain` | `/opt/dev-projects/controlbrain` | Shared TypeScript package; Compose build |
| `@songbrain` | `/opt/dev-projects/songbrain` | Docker Compose production profile |
| `@worldgraphstudio` | `/opt/dev-projects/worldgraphstudio` | WordPress, MariaDB, Node; multi-container Compose |
| `@morphazoid` | `/opt/dev-projects/morphazoid` | WebAudio application; Compose build, native-audio caveats |

List the deployed source of truth:

```bash
/opt/core-services/scripts/stack projects | jq
```

Tags, configured aliases, and canonical paths resolve to the same profile. Tags
are recommended because they are explicit and stable.

## Chat requests

### Durable project work

```text
/durable Update @audiobrain user documentation to match current source. Read its
profile instruction files first, edit the host files, validate with the profile's
Docker strategy, and report changed files plus actual validation results.
```

### Read-only audit

```text
/durable Audit @videobrain routing and deployment state. Do not modify files.
Return grounded findings with source paths, current blockers, and verification
commands actually run.
```

### Cross-project task

```text
/durable Compare @controlbrain and @videobrain API compatibility. Resolve both
profiles, inspect current package contracts, run the documented containerized
checks, and report any version-skew blockers. Do not change source.
```

The selected chat model is forwarded into the inner Agent Framework task. A new
chat has an independent session/model route; profile resolution occurs before
planning.

## Direct Task Gateway request

Gateway base URL: `http://127.0.0.1:8020`. Requests require the stored service
token plus `X-Actor-ID` and `X-Subject-ID`. Do not paste the token into docs,
chat, shell history, or task payloads.

### Agent Framework workflow

```json
{
  "idempotency_key": "project-audit-2026-12-11-01",
  "task": {
    "request_id": "project-audit-2026-12-11-01",
    "message": "Audit @audiobrain documentation without modifying files.",
    "workflow": "agent_v1",
    "session_id": "agent-session-project-audit-01",
    "subject_id": "USER_ID",
    "chat_id": "CHAT_ID",
    "model": "MODEL_ID"
  }
}
```

`agent_v1` uses the MAF planner/generator/evaluator and MAF step checkpoints. It
does not automatically run through LangGraph. The planner and evaluator are
tool-free; the generator executes one checkpointed plan step at a time. See
[pipeline-stages.md](pipeline-stages.md) before changing this contract.

### Allowlisted LangGraph workflow

```json
{
  "idempotency_key": "normalize-example-01",
  "task": {
    "request_id": "normalize-example-01",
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

Expected output fields:

```json
{
  "workflow": "langgraph_v1",
  "graph_name": "normalize_text",
  "normalized_message": "normalize me",
  "engine": "langgraph",
  "checkpoint_thread_id": "normalize-example-01"
}
```

The `request_id` is the PostgreSQL checkpoint `thread_id` and correlation ID.
Reusing the same idempotency key with different input is rejected.

### Scoped retrieval graph

`retrieval_answer` retrieves, deduplicates, reranks, and assesses scoped memory
evidence. It performs at most three retrieval rounds and does not call a model.
The parent agent remains responsible for synthesizing a natural-language answer
and must preserve uncertainty when `evidence_sufficient` is false.

```json
{
  "idempotency_key": "retrieval-example-01",
  "task": {
    "request_id": "retrieval-example-01",
    "message": "How is @audiobrain validated?",
    "workflow": "langgraph_v1",
    "graph_name": "retrieval_answer",
    "engine": "langgraph",
    "subject_id": "USER_ID",
    "chat_id": "CHAT_ID",
    "parent_run_id": "PARENT_RUN_ID",
    "parent_task_id": "PARENT_TASK_ID",
    "retrieval_scopes": [
      {"type": "project", "id": "audiobrain"}
    ],
    "retrieval_limit": 8,
    "retrieval_max_rounds": 3,
    "retrieval_min_similarity": 0.35,
    "retrieval_max_age_days": 30
  }
}
```

The output includes `retrieval_evidence`, every `retrieval_queries` refinement,
`retrieval_rounds`, `evidence_sufficient`, and `evidence_gaps`. Evidence is
bounded by `retrieval_limit`. Retrieval service failures fail the child task
explicitly rather than returning an empty successful package.

## Agent-created LangGraph child

Inside an authenticated platform `agent_v1` generator run:

```text
langgraph_submit(
  graph_name="normalize_text",
  input_text="  Normalize Me  "
)

langgraph_submit(
  graph_name="retrieval_answer",
  input_text="How is this project validated?",
  project_id="audiobrain"
)
```

The tool:

1. derives a deterministic child request ID from chat, parent run/task, graph,
   and input;
2. copies trusted subject/chat/parent lineage from execution context;
3. submits `langgraph_v1` through Gateway and Hatchet;
4. polls or cancels the child with its parent;
5. returns bounded JSON evidence containing child platform ID, request ID,
   graph, status, output, and error.

It intentionally refuses calls outside an authenticated platform-task lineage.

### Verify Agent Framework graph usage end to end

```bash
cd /opt/core-services
./test-utilities/run langgraph-e2e
```

This live canary checks stack health, verifies `langgraph_submit` is registered
as an Agent Framework local tool, binds unique trusted parent lineage, and
invokes `retrieval_answer` with an explicit `audiobrain` project scope. It then
asserts Gateway actor/subject ownership, typed scope propagation, Hatchet
completion, the `engine.langgraph.retrieval_answer` structured-log stage,
bounded retrieval rounds, matching checkpoint/request IDs, and child trace
lineage. It does not depend on a model choosing the tool.

## Inspect a task

```bash
# Gateway view
curl -fsS -H "Authorization: Bearer $TASK_GATEWAY_SERVICE_TOKEN" \
  -H 'X-Actor-ID: agent-framework' \
  -H 'X-Subject-ID: USER_ID' \
  http://127.0.0.1:8020/v1/tasks/PLATFORM_TASK_ID | jq

# Full Gateway + Hatchet trace
curl -fsS -H "Authorization: Bearer $TASK_GATEWAY_SERVICE_TOKEN" \
  -H 'X-Actor-ID: agent-framework' \
  -H 'X-Subject-ID: USER_ID' \
  http://127.0.0.1:8020/v1/tasks/PLATFORM_TASK_ID/trace | jq

# Cross-service run logs
/opt/core-services/scripts/stack trace RUN_ID

# LangGraph checkpoint rows
docker exec task-platform-checkpoint-postgres-1 \
  psql -U task_checkpoint_app -d task_checkpoints \
  -c "select thread_id, checkpoint_ns, checkpoint_id from checkpoints where thread_id='REQUEST_ID' order by checkpoint_id;"
```

## Author another graph

Graphs are code-defined allowlists, not user-provided Python or YAML.

1. Add a typed state and deterministic/replay-safe node functions in a focused
   module under `task_platform/engines/`.
2. Implement an engine that compiles `StateGraph` with
   `AsyncPostgresSaver`, invokes with `thread_id=request.request_id`, and returns
   a typed `SmokeTaskOutput` plus `ExecutionTrace`.
3. Register the graph name in `GRAPH_REGISTRY` in
   `task_platform/engines/langgraph.py`.
4. Add the graph name to `GraphName` in `task_platform/contracts.py`. This is
  the API allowlist.
5. Add tests for contract rejection, graph selection, output, checkpoint rows,
   lineage, idempotency, cancellation, replay safety, and classified failures.
6. If MAF may select it, update `langgraph_submit` docstrings/prompts and ensure
   its input/output are bounded and safe for model use.
7. Update this cookbook and [agent-task-routing.md](agent-task-routing.md).
8. Rebuild/recreate Task Platform with both Compose files:

```bash
cd /opt/core-services/task-platform
docker compose -p task-platform \
  -f compose.yaml -f compose.ports.yaml \
  --env-file .env.local \
  build worker gateway
docker compose -p task-platform \
  -f compose.yaml -f compose.ports.yaml \
  --env-file .env.local \
  up -d --force-recreate --wait worker gateway
```

## Structured graph request template

Use this template when proposing a graph so implementation does not have to
infer durability, security, or replay requirements:

```text
Graph ID: snake_case stable identifier
Purpose: one sentence describing the bounded workflow
Invocation: direct Gateway | agent langgraph_submit child | both
Input schema: fields, types, size limits, sensitive-data rules
Output schema: fields, types, maximum size, evidence requirements
State schema: checkpointed fields and fields that must never be checkpointed
Nodes: ordered node names and each node's single responsibility
Edges: normal, conditional, retry, and terminal transitions
External effects: files, APIs, containers, messages, or none
Replay safety: idempotency key and how every effect avoids duplication
Timeouts/retries: per-node and whole-graph budgets
Interrupts: approval/input conditions and resume payload, or none
Failure classes: expected code, retryability, and ambiguity for each boundary
Lineage: required chat, parent run/task, user, and project profile fields
Models/tools: model route and allowlisted tools per node
Validation: tests, checkpoint assertions, and end-to-end acceptance criteria
Migration: behavior for existing checkpoints when graph state changes
```

Prefer small graph state containing references and bounded evidence. Do not put
credentials, entire chat histories, large tool outputs, or mutable external
objects into checkpoints.

## Current limitations

- `normalize_text` and `retrieval_answer` are deployed in `GRAPH_REGISTRY`.
- `retrieval_answer` currently accepts an explicit project scope through the
  MAF child tool. Direct Gateway callers may use any typed allowlisted scope.
- `normalize_v1` with `engine=langgraph` is retained as a smoke/comparison path;
  use `langgraph_v1 + graph_name` for explicit registered graphs.
- `agent_v1` is MAF durability, not LangGraph durability. LangGraph appears only
  when selected explicitly or called as a child tool.
- There is no runtime graph upload, arbitrary node selection, or user-authored
  executable graph payload. This is intentional.
- Current graphs run to completion without interrupts/approval/resume. A new
  graph needing human input must define and test its interrupt/resume contract.
