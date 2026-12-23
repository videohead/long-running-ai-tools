# Agent Framework Service

This service is the implementation harness for Core Services project-work
sessions. It resolves project profiles, assembles durable context, produces a
plan, executes approved tools, checkpoints each step, and evaluates actual
results. It is the authority for agent execution, but not for queue admission:
configured platform tasks are supervised externally by the Task Gateway and
Hatchet.

The platform path (`POST /platform/tasks`) runs an **intake pipeline** before
committing any durable run: a triage agent classifies and routes the request
(answer / atomic / decompose, with a confirm-back gate for vague asks), a
planner authors a real multi-step plan, and an estimator forecasts its cost up
front. A multi-step plan is **orchestrated** — written to PG/vector, then fanned
out into one Hatchet child task per step — instead of running as a single
monolithic task. See
[`../docs/agent-task-routing.md`](../docs/agent-task-routing.md) for the routing
and orchestration contract and
[`../docs/pipeline-stages.md`](../docs/pipeline-stages.md) for the stage
boundary.

Read [`../docs/long-running-project-work.md`](../docs/long-running-project-work.md)
for the end-to-end session contract.

## Docker-only deployment

This service MUST run exclusively in Docker. Do not attempt to run it on the
host machine.

## Why Docker-Only?

- **Isolation**: Dependencies and configuration are contained and won't conflict with the host
- **Resource Management**: CPU, memory, and GPU resources are properly allocated and limited
- **Port Management**: All ports are mapped consistently through Docker networking
- **Easy Restart**: Clean stop/start cycles through Docker Compose
- **Consistency**: Ensures the entire stack behaves identically across environments

## Startup

**Use the main stack script (recommended):**
```bash
bash /opt/core-services/scripts/stack start
```

**Or start this service's Docker Compose directly** (run from this directory so
Compose finds `docker-compose.yml`):
```bash
cd /opt/core-services/agent-framework-service
docker compose up -d --build
docker compose logs -f
```

The Compose project name is `agent-framework-service`. If you run Compose from
any other directory, pass the file and project explicitly:
`docker compose -p agent-framework-service -f /opt/core-services/agent-framework-service/docker-compose.yml ...`
(or just use the stack script, which does this for you).

## Services in this project

One image (`agent-framework-service:latest`, built from this directory) backs
four Compose services:

| Compose service | Container | Loopback port | Role |
| --- | --- | --- | --- |
| `agent-framework` | `agent-framework` | `127.0.0.1:8000` | The harness API (`app:app`). |
| `agent-framework-mcp` | `agent-framework-mcp` | `127.0.0.1:8642` | Streamable-HTTP MCP bridge for external MCP clients (VS Code Copilot Chat, etc.). |
| `session-store` | `agent-framework-session-store` | `127.0.0.1:8012` | Durable session API (only component that talks to Postgres). |
| `memory-service` | `agent-framework-memory` | `127.0.0.1:8003` | Scoped pgvector semantic memory + local FastEmbed embeddings. |
| host `scripts/init-env.sh` | host script | none | Provisions the MCP bridge bearer key into `.env.mcp-bridge` (mode 0600), preserving any existing key. Run by `scripts/stack start`; it is not a Compose service. |

Both `session-store` and `memory-service` connect to the **separate**
`agent-vector-db` compose project (`docker-compose.vector.yml`, pgvector on
`127.0.0.1:5435`, db `agent_vectors`). That DB lives in its own Compose project,
so a project-scoped `down` of this stack never tears it down.

The harness also mounts an optional browser-mesh MCP peer at
`127.0.0.1:8010` (`BROWSER_MCP_URL`, the `browser-mcp` project) as a second MCP
tool.

## Shutdown

**Via main stack script (full stop):**
```bash
bash /opt/core-services/scripts/stack stop
```

**Full teardown of just this project, including orphan/leftover one-shot
containers** (e.g. `agent-framework-service-agent-framework-run-*` left by
earlier `docker compose run` calls):
```bash
cd /opt/core-services/agent-framework-service
docker compose down --remove-orphans
```
Omit `-v` so the embedding-model cache survives; the MCP bearer key is an
ignored host file. The pgvector data volume belongs to the `agent-vector-db`
project and is untouched.
The stack script's `down` verb does this orphan-removing teardown across all
projects.

**To restart after source edits** (the image bakes the source, there is no bind
mount, so a rebuild is required):
```bash
cd /opt/core-services/agent-framework-service
docker compose build agent-framework
docker compose up -d --force-recreate agent-framework agent-framework-mcp
```
Recreating `agent-framework` does NOT recreate the `agent-framework-mcp` bridge
(separate container, same image), so when you change `mcp_bridge.py` or
`mcp_http_bridge.py` you must recreate `agent-framework-mcp` too.

## Documentation

For current platform behavior, use:

- [`../docs/long-running-project-work.md`](../docs/long-running-project-work.md)
- [`../docs/pipeline-stages.md`](../docs/pipeline-stages.md)
- [`../docs/agent-task-routing.md`](../docs/agent-task-routing.md)
- [`../docs/project-context-memory.md`](../docs/project-context-memory.md)
- [`../docs/tool-chain-logging.md`](../docs/tool-chain-logging.md)

---

## Harness shape

The service is the multiagent harness between the model broker and MCP gateway:

```text
client -> agent-framework-service -> local Stage proxy -> local or LAN model
```

- The harness connects directly to the LiteLLM proxy at
  `http://127.0.0.1:4200/v1` and uses the configured model ID from the LiteLLM
  inventory. It can select another available tool-capable model when that
  preferred model is unavailable.
- **Agent Framework Service** runs the staged harness and delegates durable
  session reads/writes to a separate HTTP service. Only the session service
  connects to Postgres.
- The current deployment connects to the Ubuntu controller at
  `http://127.0.0.1:8001/mcp`; the separate agent-framework MCP bridge is for
  external clients, not the harness's own tool source. The existing image
  still labels its client `agent-framework-mcp`; this is a compatibility
  label, not the identity of the Ubuntu controller.

The LiteLLM master key is loaded from the shared LiteLLM `.env` file and is
used by the harness for authenticated model discovery and inference.

## Operations

- `GET /health` is process liveness only.
- `GET /ready` gates on LiteLLM, the session-store API, the memory service, and the harness MCP connection (loaded-tool count). The `model_router` and `mcp` (browser-mcp peer) dependency readings are advisory and shown in the body without gating readiness. Docker health uses this endpoint.
- `GET /diagnostics` returns the redacted dependency snapshot, harness roles, MCP tool count, and the last 50 detected issues.
- `POST /chat` runs planner → generator → evaluator and accepts `{"message":"...","session_id":"..."}`. Reuse the returned session ID for multi-turn state.
- `POST /tasks` admits a checkpointed request-reply task and returns promptly.
- `GET /tasks/session/{session_id}` projects the durable task for the chatbot
  to poll, inspect, continue, or explain.
- `POST /platform/tasks` admits an operator task through the Task Gateway and
  Hatchet.

### Completion and partial work

The synchronous pipeline is bounded by the 30-minute `MAX_RUN_SECONDS`
ceiling. A durable task is different: it executes one generator invocation per
plan step, with a 600-second default step timeout and a seven-day total budget.
The session is saved at each step boundary even when a later step fails or
times out; a timed-out request may already have changed host files.

The response includes `status` (`completed` or `incomplete`), `pending_tasks`,
and `finish_reason`, alongside `response`, `session_id`, and `model`. Only the
last assistant report is returned, not the concatenation of progress messages.
Open todos, token limits, a timeout, or an absent final report produce
`incomplete`, not a success claim. HTTP 200 means the request was handled, not
that the requested project changes were completed or validated. Check the
report for actual edits and test results. Continue incomplete work with the
same session ID after inspecting its partial changes; do not blindly replay it.
Only one request may execute per session at a time. Overlapping requests return
HTTP 409 immediately and do not start or queue more work. The guard is released
on success, error, timeout, and cancellation. Working session state is saved
on errors and cancellation as well as normal completion. `/diagnostics`
includes the number of active runs.

Run the completion regression tests inside the service image:

```bash
docker compose run --rm --no-deps \
  -v "$PWD/test_app.py:/app/test_app.py:ro" \
  -v "$PWD/test_redesign.py:/app/test_redesign.py:ro" \
  --entrypoint python agent-framework -m unittest -v test_app test_redesign
```

Application events are JSON lines on stdout. Dependency state changes and agent runs include component, request ID, session ID, duration, and status fields. Docker keeps three rotated 10 MB log files.

```bash
docker compose up -d --build
curl -fsS http://127.0.0.1:8000/ready | jq
curl -fsS http://127.0.0.1:8000/diagnostics | jq
docker compose logs --since=10m agent-framework
```

A healthy end-to-end MCP smoke request is:

```bash
curl -fsS -X POST http://127.0.0.1:8000/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"Use ubuntu-controller:get_system_info and return the operating system name."}'
```

### Pipeline, context, and memory services

Project profiles can be selected explicitly with stable tags such as
`@audiobrain`; inspect all deployed tags with
`/opt/core-services/scripts/stack projects | jq`. Copy-paste durable requests,
LangGraph child calls, direct Gateway JSON, and graph authoring steps are in
[`../docs/structured-task-cookbook.md`](../docs/structured-task-cookbook.md).

Every `/chat` and `/route` invocation runs one planner/generator/evaluator
pipeline. Durable `/tasks` and `/platform/tasks` runs use the same agents but
execute the generator once per plan step and checkpoint after each step.
Workflow classifications are planner hints, not separate system-prompt agents.
The evaluator verifies only the supplied plan and execution evidence;
unverifiable claims are marked partial. Planner and evaluator remain tool-free.
Model and function calls pass through lifecycle middleware
(`before_model_call`, `after_model_call`, `before_tool_call`, and
`after_tool_call`). Register application callbacks with
`context_manager.hooks.register(event, callback)`.

The detailed stage prompts, session isolation, per-step prompt composition,
time/output budgets, trace events, and tuning variables are documented in
[`../docs/pipeline-stages.md`](../docs/pipeline-stages.md).

The session-store service exposes create/get/update/append/compact/reset/list
operations over HTTP and persists MAF session state in the existing Postgres
`agent_sessions` table. This keeps the model orchestrator stateless with
respect to durable storage while preserving existing session records. Planner,
generator, and evaluator transcripts remain in separate per-stage contexts;
the parent conversation log seeds each stage on first use.
The session-store API listens on loopback port `8012` to avoid the auth
gateway's existing port `8002`.

Context usage is estimated at approximately four characters per token. When
the configured threshold is reached, old messages are summarized in the active
context and the full messages are retained in the session's archived history.
Use `POST /sessions/{session_id}/context/reset` to clear active context while
preserving that archive.

The `memory-service` supports `user`, `project`, `session`, and `task` scopes.
Every record carries provenance, confidence, optional source revision and
expiration, and an active-content hash used to deduplicate repeated writes.
`POST /memory/query` excludes expired and superseded records. When a caller
does not supply a current project revision, revision-tagged records are
excluded; revisionless records remain eligible only within the configured age
window. Retrieved memory is always labeled as untrusted context.

Durable `/tasks` and `/platform/tasks` work retrieves memory before planning
and before every plan step. `GET /tasks/{task_id}` exposes `project_scopes`,
`working_context`, and `memory_events`, including each retrieval phase, query
ID, selected memory IDs, duration, and errors. Logs use the same `run_id`,
`session_id`, `chat_id`, and `task_id` fields for correlation. Only evaluator-
verified `PASS` tasks write automatic task summaries; those summaries expire
after `TASK_MEMORY_TTL_DAYS` (14 by default).

Inspect a project scope directly:

```bash
curl -fsS 'http://127.0.0.1:8003/memory?subject_id=USER_ID&scope_type=project&scope_id=%2Fopt%2Fdev-projects%2Fvideobrain' | jq
```

Preview stale-memory deletion through the main service. Purge defaults to a
dry run and returns IDs, provenance, expiration, and content previews:

```bash
curl -fsS -X POST http://127.0.0.1:8000/memory/purge \
  -H 'Content-Type: application/json' \
  -d '{"subject_id":"USER_ID","scope_type":"project","scope_id":"/opt/dev-projects/videobrain","older_than_days":30}' | jq
```

Repeat with `"dry_run":false` only after reviewing `matches`. To remove only
records whose TTL has elapsed, send `"expired_only":true`; to remove memories
from an obsolete revision, provide `source_revision`. A purge without at least
one filter is rejected, and operations matching more than 1,000 records must be
narrowed first.

For long prompts, memory search uses at most the first 4,000 characters; the
full prompt is still passed unchanged to the agent pipeline.
The service uses the existing pgvector database and runs
`BAAI/bge-small-en-v1.5` locally through FastEmbed (384 dimensions); memory text
is not sent to LiteLLM or an external embedding provider. The model weights are
downloaded on first startup and persisted in the `agent-memory-model-cache`
Docker volume. Readiness remains unhealthy until both the database and local
embedding model are available. The BGE model is English-focused; change
`MEMORY_EMBEDDING_MODEL` and `MEMORY_EMBEDDING_DIMENSIONS` together if replacing
it with another FastEmbed-supported model.

The planner, generator, and evaluator use independent chat clients. Set
`PLANNER_MODEL`, `GENERATOR_MODEL`, or `EVALUATOR_MODEL` to override an
individual stage; an explicit `model` in a chat request overrides all three.

Focused redesign regression tests run inside Docker:

```bash
docker compose run --rm --no-deps \
  -v "$PWD/test_redesign.py:/app/test_redesign.py:ro" \
  --entrypoint python agent-framework -m unittest -v test_redesign
```
