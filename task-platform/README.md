# Task Platform

This project makes project-work sessions durable at the platform boundary. It
owns authenticated admission, idempotent task identity, Hatchet queueing and
recovery, status projection, cancellation, and typed execution. For a configured
operator, a chat's long-running Agent Framework task enters this layer so it can
survive beyond one web request or process loop.

The root `scripts/stack` manages its lifecycle with Hatchet. `agent_v1` durably
supervises the existing
host/browser-capable Agent Framework task runner. `normalize_v1` remains as the
direct/LangGraph smoke and failure-injection workflow. `langgraph_v1` is the
typed, allowlisted child-workflow surface used by MAF's `langgraph_submit` tool
and by direct platform callers. Its registry contains the normalization canary
and a bounded, model-free `retrieval_answer` graph that returns scoped memory
evidence and gap metadata for parent-agent synthesis. See
[`../docs/agent-task-routing.md`](../docs/agent-task-routing.md).
Use [`../docs/structured-task-cookbook.md`](../docs/structured-task-cookbook.md)
for concrete Gateway payloads, `langgraph_submit` examples, checkpoint queries,
and the new-graph checklist.

See [`../docs/long-running-project-work.md`](../docs/long-running-project-work.md)
for the distinction between Agent Framework checkpoints and platform-level
durability.

## Services

- `gateway`: authenticated Task Gateway on `http://127.0.0.1:8020`.
- `gateway-postgres`: platform-task mapping, immutable ownership metadata,
  idempotency keys, and admission audit events on `127.0.0.1:15437`.
- `worker`: Hatchet Python worker with `agent_v1` supervision and the retained
  direct/LangGraph smoke workflow plus the `langgraph_v1` graph registry.
- `checkpoint-postgres`: dedicated LangGraph checkpoint database on
  `127.0.0.1:15436`.

Hatchet control-plane state remains in the separate `hatchet-control` project.

## Lifecycle

```sh
./scripts/control build
./scripts/control start
./scripts/control smoke direct
./scripts/control smoke langgraph
./scripts/control status
```

For integrated lifecycle management use:

```sh
/opt/core-services/scripts/stack start
/opt/core-services/scripts/stack status
/opt/core-services/scripts/stack stop
```

Gateway requests require `Authorization: Bearer <TASK_GATEWAY_SERVICE_TOKEN>`,
`X-Actor-ID`, and `X-Subject-ID`. The generated token is stored in ignored
`.env.local`; object authorization is based on the stored subject, never on a
platform task ID or Hatchet run ID.

### Gateway API

- `POST /v1/tasks`: admit an idempotent task and return a platform task ID.
- `GET /v1/tasks/{id}`: project authoritative Hatchet status and output.
- `GET /v1/tasks/{id}/events`: return persisted platform audit events plus the
  current Hatchet lifecycle projection.
- `GET /v1/tasks/{id}/trace`: join Gateway identity/audit events with
  authoritative Hatchet status, errors, attempts, and structured task logs.
- `POST /v1/tasks/{id}/cancel`: request Hatchet cancellation and persist the
  cancellation audit event.

The Gateway stores platform-to-Hatchet mapping, immutable actor/subject identity,
the subject-scoped idempotency key and request digest, and audit events. It does
not copy Hatchet's task lifecycle or run history. PostgreSQL advisory locks make
concurrent duplicate admission serialize across Gateway replicas.

Cross-subject lookup and missing tasks return indistinguishable `404` responses.
Missing or invalid service credentials return `401`; conflicting reuse of an
idempotency key returns `409`.

## Failure matrix

Run the complete isolated boundary suite with:

```sh
./scripts/failure-matrix.sh
```

The harness restores every stopped service through an exit trap and writes a
JSON report under `evidence/`. It verifies authentication, object policy,
idempotency, Gateway PostgreSQL, Hatchet admission, worker availability,
execution-engine failure, LangGraph checkpoint failure, and Gateway persistence
loss after Hatchet admission but before run binding.

Admission is journaled before Hatchet is called. Hatchet deduplicates by task
request ID, so an incomplete journal can retry, recover the existing Hatchet run,
and bind it to the same platform task without duplicate execution.

The direct and LangGraph engines implement the same domain contract. LangGraph
checkpoints use the request ID as a thread ID, while Hatchet remains authoritative
for task admission and terminal state.

## Execution telemetry

Every successful output includes a versioned execution trace with the caller's
correlation ID; Hatchet workflow run, task run, worker, retry, and attempt IDs;
ordered stage timestamps and durations; and the LangGraph checkpoint thread ID
when that engine is selected.

The worker writes structured `execution.started`, `execution.completed`, and
`execution.failed` records to Hatchet task logs. Failures have a stable category
and code plus retryable and ambiguous-outcome flags, then propagate so Hatchet
remains authoritative for failure and retry state.

## Human-readable run labels

A task may carry a `display_name` on its contract (`SmokeTaskInput.display_name`).
The Gateway backend forwards it to Hatchet as `additional_metadata["name"]`,
which Hatchet surfaces as the run's display name in the dashboard, alongside
readable `objective`, `model`, `subject`, and `workflow` metadata keys. The
Agent Framework platform orchestrator sets this so each fanned-out step shows a
scannable label (objective · step title · model) instead of only the static
service workflow name and the auto-injected, opaque `traceparent` trace-context
hex. `request_id` and `chat_id` are still attached for joins, but a person can
read the objective/step/agent without decoding any ids.