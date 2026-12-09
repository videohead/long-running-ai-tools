# Task Service with an Independent LangGraph Runtime

Status: **Superseded — retained as a Hatchet acceptance and fallback contract**

Last reviewed: 2026-12-08

See [Hatchet Adoption Plan](hatchet-adoption-plan.md). Do not implement this
custom control plane unless the Hatchet proof-of-concept fails a required gate.

## Recommendation

Extract long-running task control from Microsoft Agent Framework into a
framework-neutral Task Service, then execute admitted tasks in an independent
LangGraph runtime.

In this architecture:

- **MAF is the conversational supervisor and task author.** It interprets user
  intent, applies policy, creates a typed task specification, follows progress,
  requests user input, and evaluates the final result.
- **Task Service is the durable control plane and system of record.** It owns
  admission, idempotency, task state, commands, events, leases, attempts,
  artifacts, budgets, and result publication.
- **LangGraph workers are the execution data plane.** They lease runnable tasks,
  execute versioned graphs, checkpoint graph state, invoke approved models and
  tools, publish events, and acknowledge terminal outcomes.
- **The chatbot remains coupled only to the stable task contract.** During
  migration, the existing Agent Framework `/tasks` API can remain as a facade;
  the end state should let the chatbot poll Task Service directly while MAF
  remains a task producer and supervisor.

This is a stronger and cleaner design than treating LangGraph as a long-running
MCP subtool. It removes the in-process `asyncio.Task` registry and task lifecycle
from MAF rather than adding a second nested lifecycle beneath it.

It is also a larger change. Adopt it only if the platform wants task execution
to become an independent capability with multiple producers, multiple execution
engines, stronger restart behavior, or worker scaling. If MAF will remain the
only producer and the current step runner is sufficient, the extraction may not
justify another control-plane service.

## Why consider extraction

The current Agent Framework service combines distinct responsibilities:

1. HTTP task admission and session-keyed deduplication
2. Canonical task state stored inside MAF `AgentSession.state["_task"]`
3. In-memory registry of active `TaskRunner` and `asyncio.Task` objects
4. Planner, generator, and evaluator construction
5. Background step execution and timeout enforcement
6. Pause, resume, cancellation, and user-input injection
7. Checkpoint writes after plan-step boundaries
8. Startup sweep of tasks orphaned by process restart
9. Progress and result response composition
10. Synchronous chat and routing APIs unrelated to durable task control

This coupling creates several constraints:

- restarting the conversational harness also interrupts every task runner;
- task identity and lookup are session-oriented rather than indexed by task ID;
- one active task per session is enforced implicitly through session state;
- task state and conversation state share one JSON document and update path;
- active controls depend on an in-memory runner being present;
- recovery requires an explicit user/API resume after the orphan sweep;
- execution engines cannot be replaced or canaried independently;
- horizontal workers would race without leases and fencing tokens;
- a failed checkpoint currently logs a warning while execution can continue,
  weakening the claim that the next side effect is durably preceded by state.

A neutral Task Service turns those implicit process behaviors into explicit,
testable contracts.

## Target architecture

```mermaid
flowchart LR
    User[User] --> Chat[Chatbot]
    Chat -->|conversation and delegation| MAF[Microsoft Agent Framework]
    MAF -->|create TaskSpec| Tasks[Task Service API]
    Chat -->|status and events| Tasks
    MAF -->|status, commands, evaluation| Tasks

    Tasks --> TaskDB[(Task database)]
    Tasks -->|lease runnable task| Worker[LangGraph worker]
    Worker -->|heartbeats, events, result| Tasks
    Worker --> Checkpoints[(LangGraph checkpoints)]
    Worker --> LiteLLM[LiteLLM]
    Worker --> Browser[Browser MCP]
    Worker --> Ubuntu[Ubuntu MCP]

    Tasks -->|waiting_input| MAF
    MAF -->|validated response| Tasks
```

Logical control flow:

```mermaid
sequenceDiagram
    participant C as Chatbot
    participant M as MAF
    participant T as Task Service
    participant W as LangGraph Worker

    C->>M: delegate request
    M->>T: POST task with TaskSpec and idempotency key
    T-->>M: 202 task_id
    M-->>C: accepted task_id
    W->>T: lease runnable task
    T-->>W: task + lease token
    loop graph execution
        W->>T: heartbeat and append events
        W->>W: checkpoint graph super-step
    end
    alt human input required
        W->>T: waiting_input + typed request
        T-->>M: event/status
        M-->>C: request user input
        C->>M: user response
        M->>T: resume command
        W->>T: claim resumed task
    else completed
        W->>T: publish result with evidence
        T-->>M: terminal event
        M->>M: evaluate result
        M-->>C: verified report
    end
```

## Ownership boundaries

### Chatbot

Owns:

- authenticated user interaction;
- transient progress rendering;
- mapping a chat turn to a MAF delegation and task ID;
- user controls that are authorized through server-side APIs.

Does not own:

- task execution;
- worker selection;
- graph state;
- direct MCP access;
- task correctness or recovery logic.

### Microsoft Agent Framework

Owns:

- conversational context and user intent;
- task decomposition or selection of a predefined workflow;
- authorization context passed into Task Service;
- creation of a framework-neutral `TaskSpec`;
- handling `waiting_input` and approvals;
- evaluating terminal evidence and composing the final answer;
- synchronous agent interactions that do not require durable task execution.

Does not own:

- canonical task records;
- queue or lease state;
- active worker registry;
- background task processes;
- LangGraph checkpoints;
- retrying or resuming workers after process failure.

### Task Service

Owns:

- durable task admission and idempotency;
- canonical state machine and compare-and-swap transitions;
- task, attempt, command, event, lease, operation, artifact, and result records;
- runnable-task selection and worker leases;
- heartbeats, lease expiry, retry policy, and fencing;
- pause/resume/cancel command intent;
- bounded event and status APIs;
- authorization and tenant/session ownership checks;
- retention, archival, and task-level audit history;
- dispatch policy from `TaskSpec.engine` and `workflow` to a compatible worker.

Does not own:

- prompts or framework-specific graph checkpoints;
- model provider credentials beyond service-to-service authorization needs;
- direct host mutation;
- user-facing interpretation of results.

### LangGraph runtime

Owns:

- registered, versioned graph implementations;
- graph thread/checkpoint IDs and checkpointer schema;
- node execution, graph routing, interrupts, and graph-level retries;
- curated LiteLLM and MCP client integrations;
- execution events and framework-neutral result envelopes;
- replay-safe node boundaries and operation idempotency keys.

Does not own:

- task admission or global task state;
- user identity or authorization policy;
- arbitrary graph code supplied by clients;
- public APIs;
- final claims of user-request completion.

## Stable TaskSpec

The contract must describe work without serializing MAF or LangGraph objects.

```json
{
  "schema_version": 1,
  "engine": "langgraph",
  "workflow": "research_v1",
  "workflow_version": "1.0.0",
  "input": {
    "goal": "Compare two architecture options",
    "context_refs": []
  },
  "identity": {
    "tenant_id": "local",
    "user_id": "...",
    "session_id": "...",
    "run_id": "..."
  },
  "requested_by": {
    "service": "agent-framework",
    "parent_task_id": null
  },
  "model_policy": {
    "preferred_model": "local/spark-qwen3.8-flash-next",
    "required_capabilities": ["tools", "structured_output"]
  },
  "tool_policy": {
    "profile": "research-readonly-v1"
  },
  "budgets": {
    "wall_seconds": 3600,
    "model_calls": 20,
    "tool_calls": 50,
    "input_tokens": 200000,
    "output_tokens": 20000,
    "artifact_bytes": 10485760
  },
  "interaction_policy": {
    "allow_interrupts": true,
    "approval_profile": "readonly"
  }
}
```

Rules:

- `engine`, `workflow`, and `workflow_version` are server allowlists, not import paths.
- Model and tool policy are policy references, not arbitrary URLs or credentials.
- `input` is schema-validated by the selected workflow before admission.
- Budgets are capped by server policy even when the producer requests more.
- A workflow version is immutable for the lifetime of an attempt. New code uses
  a new version; resuming old checkpoints requires the old implementation or a
  tested migration.

## Task state machine

Separate desired control state from observed execution state. A cancel request
is not the same as a cancelled task.

```mermaid
stateDiagram-v2
    [*] --> queued
  queued --> cancelled: cancel before lease
    queued --> leased
    leased --> running
    running --> waiting_input
    waiting_input --> queued: resume command
  running --> pause_requested
  pause_requested --> paused: worker acknowledges safe point
  paused --> queued: resume command
  running --> execution_succeeded
  execution_succeeded --> evaluating
  evaluating --> succeeded: MAF accepts evidence
  evaluating --> failed: MAF rejects or cannot verify
    running --> failed
    running --> retry_wait
    retry_wait --> queued
    leased --> cancel_requested
    running --> cancel_requested
    waiting_input --> cancel_requested
  pause_requested --> cancel_requested
  paused --> cancelled: cancel while quiescent
    cancel_requested --> cancelled
    cancel_requested --> failed: cancellation failed or outcome ambiguous
    leased --> queued: lease expired, retry allowed
    running --> queued: lease expired, retry allowed
```

Suggested canonical statuses:

- `queued`
- `leased`
- `running`
- `waiting_input`
- `pause_requested`
- `paused`
- `retry_wait`
- `cancel_requested`
- `execution_succeeded`
- `evaluating`
- `succeeded`
- `failed`
- `cancelled`

Use `paused` only after the worker has acknowledged a safe quiescent point. Do
not use it to represent an interrupt, lost worker, pending pause request, or
required user input. Those conditions have different recovery and authorization
semantics.

`execution_succeeded` means the LangGraph worker finished and published a result;
it is not user-visible success. MAF (or a future registered evaluator) must claim
an evaluation lease, inspect the evidence, and commit `succeeded` or `failed`.
If evaluation is unavailable, the task remains explicitly unevaluated rather
than allowing the chatbot to report completion.

## Persistence model

Use relational tables for task control instead of embedding task state in the
MAF session JSON document.

### `tasks`

Canonical user-visible task identity and current state.

Important fields:

- `task_id` UUID primary key
- `tenant_id`, `user_id`, `session_id`, `run_id`
- `idempotency_key` with a scoped unique constraint
- `spec` JSONB and `spec_schema_version`
- `engine`, `workflow`, `workflow_version`
- `status`, `desired_state`, `priority`
- aggregate budgets consumed
- current attempt and latest event ID
- terminal result summary and error classification
- created, updated, started, and finished timestamps
- optimistic `version` integer

### `task_attempts`

One row per worker attempt.

- attempt number and reason
- engine and worker identity
- lease token, fencing token, expiry, and heartbeat
- graph thread and checkpoint identifiers
- started/finished timestamps
- outcome and retry classification

Execution and evaluation should use distinct attempt kinds or tables. A MAF
evaluation attempt must not acquire the LangGraph execution lease or rewrite its
checkpoint references.

### `task_events`

Append-only bounded event payloads ordered by a task-local or global monotonic ID.

- lifecycle transitions
- lease and heartbeat changes
- graph node/task/checkpoint events
- tool start/finish summaries
- budget usage
- interrupt requests and command acknowledgements
- terminal result publication

Events are an audit and progress surface, not an event-sourced reconstruction of
all task state in the first version. Canonical state remains in `tasks` and
`task_attempts` transactions.

### `task_commands`

Durable command intent:

- pause
- resume with typed input
- cancel
- retry

Commands carry idempotency keys, issuer identity, expected task version, status,
and acknowledgement details. Workers observe commands through the Task Service;
they do not accept unaudited direct control requests.

### `task_operations`

Operation ledger for external effects:

- operation key unique per logical effect
- task, attempt, node, and tool identity
- intent, started, committed, failed, or unknown status
- input digest and bounded result/evidence reference

This supports deduplication and honest ambiguous-outcome reporting. It does not
magically make every MCP operation transactional.

### `task_artifacts`

Metadata and references only. Large artifacts belong in bounded file/object
storage, not task events or checkpoint JSON.

### LangGraph checkpoint tables

Keep the supported LangGraph checkpoint schema separate from Task Service tables
and owned by the LangGraph runtime's database role. Task Service stores only the
thread and latest checkpoint references required for correlation and recovery.

## Worker state and task state are different

This separation is a correctness invariant:

- **LangGraph checkpoint state** answers: "From which graph super-step or node
  can execution be reconstructed?"
- **Task Service state** answers: "Which attempt is authorized to execute, what
  control state applies, and has an authorized result or verdict been committed?"

Neither state implies the other. In particular:

- a durable graph checkpoint does not prove the attempt still holds its lease;
- a final graph checkpoint does not make the task `execution_succeeded`;
- a `running` Task Service record does not prove the worker has checkpointed its
  most recent in-memory progress;
- an expired lease does not prove execution failed;
- a broker acknowledgement does not prove graph or task completion.

The worker may persist a graph checkpoint and crash before reporting the new
checkpoint reference, result, or status to Task Service. Task Service must treat
the expired attempt as **lost with recoverable state to inspect**, not infer
failure or success from checkpoint existence.

Conversely, a worker with an expired or superseded lease may still finish local
execution. Its result is stale and must be rejected even if its graph reached
`END`. Only the current attempt's lease secret and fencing epoch authorize a
Task Service transition.

### Checkpoint ownership metadata

Every graph thread/checkpoint used for durable tasks must be attributable to:

- task ID;
- execution attempt ID;
- fencing epoch;
- workflow and immutable workflow version;
- checkpoint namespace and checkpoint ID;
- creation timestamp.

This metadata is for correlation and recovery validation. It is not an
authorization token. A worker cannot gain ownership by presenting a checkpoint
created by another attempt.

### Lease-expiry reconciliation

When an execution lease expires:

1. Atomically mark the attempt `lease_expired` and remove it as current owner.
2. Increment the task execution fencing epoch before another attempt can claim.
3. Record an audit event containing the last checkpoint reference known to Task
  Service; do not mark the task failed or succeeded.
4. Check the operation ledger for `started` or `unknown` external effects. If an
  effect outcome is ambiguous, move the task to an explicit
  `recovery_required` state for review/reconciliation.
5. Otherwise move the task to `recovery_pending` (or directly `queued` only when
  policy permits automatic recovery).
6. A new attempt claims the task and, using its new fence, inspects the graph
  thread for the latest checkpoint compatible with the same task and workflow
  version. It may recover progress written by the expired attempt.
7. The new attempt records the adopted checkpoint ID in Task Service before
  continuing graph execution.
8. Any late heartbeat, event, checkpoint-reference update, failure, or result
  from the expired attempt is rejected by fence validation.

Suggested additional statuses:

- `recovery_pending`: no current owner; automatic recovery may inspect/adopt a checkpoint;
- `recovery_required`: operator or workflow reconciliation is required because
  an external effect or checkpoint compatibility is ambiguous.

Checkpoint adoption must never copy the expired attempt's authority. The new
attempt gets a new lease secret and epoch while reusing only compatible workflow
state.

### Completion transaction

Worker completion is a fenced Task Service operation, not a property discovered
by reading LangGraph state. The current worker submits:

- task and attempt IDs;
- lease secret and exact fencing epoch;
- expected task version;
- final checkpoint reference;
- bounded result and evidence;
- final budget counters and operation-ledger summary.

Task Service verifies ownership and commits the attempt outcome, result record,
`execution_succeeded` transition, and audit event in one transaction. If the
transaction fails or ownership is stale, no completion is accepted. A later
reconciler may recover from the graph checkpoint, but it cannot retroactively
accept the stale worker's result without a newly authorized attempt and explicit
evidence validation.

## Leasing without a new queue

For the current single-host scale, PostgreSQL can provide durable queue and lease
semantics without adding Redis, RabbitMQ, or another broker.

Worker claim algorithm:

1. Begin transaction.
2. Select one eligible `queued` task for the worker's registered engine and
   workflow using `FOR UPDATE SKIP LOCKED`.
3. Insert an attempt or assign the next attempt number.
4. Increment a monotonic fencing token.
5. Set task to `leased`, record worker and lease expiry.
6. Commit and return the task specification plus lease/fencing token.

Every heartbeat, event append that changes attempt state, and terminal commit
must include the current attempt ID, lease token, and fencing token. Task Service
rejects stale workers after a lease has been reassigned.

Why fencing matters: worker A may pause during a network partition, lose its
lease, then wake after worker B has acquired the same task. A plain expiry check
does not stop worker A from writing late results or invoking more effects.

The checkpointer does not provide this fence. Task Service and participating
effect sinks enforce it. Checkpoint writes from a stale attempt may remain in
checkpoint history, but the reconciler adopts only checkpoints whose task,
workflow version, ancestry, and operation state pass recovery policy.

Leases do not prevent duplicate external side effects. Node and operation-level
idempotency remains required.

The complete authentication, object-authorization, operation-grant, fencing,
and optional broker design is specified in
[Task Service Authorization, Fencing, and Queue Options](task-service-authz-fencing-and-queues.md).

## LangGraph worker lifecycle

1. Register supported engine, workflow names/versions, and capability profiles.
2. Claim a compatible task lease from Task Service.
3. Derive or load the LangGraph `thread_id` for the attempt.
4. Start a new graph with input, or adopt and continue unfinished work from a
  compatible checkpoint under the new attempt and fence. Record adoption in
  Task Service before invoking the next node.
5. Heartbeat independently of long model and tool calls.
6. Stream bounded structured events to Task Service.
7. Observe commands at safe points and before external side effects.
8. On interrupt, checkpoint first, then transition task to `waiting_input` with
   a typed request.
9. On success, commit a framework-neutral result with evidence and budget usage.
10. On error, classify retryability and external-effect ambiguity.
11. Stop all writes immediately if the lease or fencing token is rejected.

Use `AsyncPostgresSaver` or the current supported PostgreSQL checkpointer. Do not
adapt LangGraph checkpoints into the MAF session API; the checkpointer contract
includes checkpoint history, pending writes, namespace, and exact-ID retrieval.

## API surface

Planning base URL: loopback-only `task-service`.

### Producer and client API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/tasks` | Idempotently admit a validated TaskSpec |
| `GET` | `/v1/tasks/{task_id}` | Canonical bounded status and result summary |
| `GET` | `/v1/tasks/{task_id}/events?after=...` | Cursor-based progress and audit events |
| `POST` | `/v1/tasks/{task_id}/commands` | Pause, resume, cancel, or retry with expected version |
| `GET` | `/v1/tasks/by-session/{session_id}` | Compatibility lookup; must define whether latest or active |
| `GET` | `/health` | Process liveness |
| `GET` | `/ready` | Database, migration, and control-plane readiness |

### Worker API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/worker/leases/claim` | Lease compatible queued work |
| `POST` | `/v1/worker/leases/{attempt_id}/heartbeat` | Renew current lease |
| `POST` | `/v1/worker/attempts/{attempt_id}/events` | Append bounded structured events |
| `POST` | `/v1/worker/attempts/{attempt_id}/waiting-input` | Publish durable interrupt |
| `POST` | `/v1/worker/attempts/{attempt_id}/complete` | Commit execution result as `execution_succeeded` |
| `POST` | `/v1/worker/attempts/{attempt_id}/fail` | Commit classified failure |
| `GET` | `/v1/worker/attempts/{attempt_id}/commands` | Observe pending controls |

### Evaluator API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/evaluator/leases/claim` | Claim an `execution_succeeded` task for evidence review |
| `POST` | `/v1/evaluator/attempts/{attempt_id}/complete` | Commit verified success, rejection, or partial outcome |
| `POST` | `/v1/evaluator/attempts/{attempt_id}/fail` | Record evaluator failure without misreporting task success |

MCP is useful for MAF to discover `task_submit`, `task_status`, `task_events`,
and `task_command` tools. Workers should use the typed HTTP API, not MCP, for
leases and high-frequency heartbeats/events.

## MAF after extraction

The Agent Framework service should become thinner:

### Keep

- `/chat` and `/route`
- planner and conversational agents
- model and MCP capability discovery for synchronous work
- memory and session context
- trace correlation
- an adapter/tool for Task Service
- terminal result evaluator

### Move

- `TaskState` canonical storage
- `TaskRegistry`
- background `asyncio.Task` execution
- task endpoints and response schemas
- orphan sweep
- pause/resume/cancel implementation
- task timeout and retry control
- task event history
- task lookup/indexing

### Retire or repurpose

- `task_runner.py` after migration; selected planner/evaluator logic may remain
  in MAF, while execution logic becomes LangGraph nodes.
- `_task` in `AgentSession.state`; retain only a lightweight reference such as
  active/recent task IDs if useful for conversational continuity.

## Where planning and evaluation should run

There are two viable boundaries.

### Recommended initial boundary: MAF plans and evaluates

1. MAF turns the user request into a typed TaskSpec or chooses a registered
   workflow.
2. LangGraph executes the workflow.
3. LangGraph commits `execution_succeeded` with bounded evidence.
4. MAF claims an evaluation lease, evaluates the evidence, and commits the
  user-visible terminal verdict.
5. MAF presents the verified result.

Benefits:

- preserves MAF's role and current user-facing behavior;
- limits LangGraph to deterministic execution ownership;
- allows comparison with current planning/evaluation quality;
- reduces migration scope.

Cost:

- the TaskSpec must carry enough structure for the independent worker;
- MAF must reconnect to terminal events after restarts.

### Later option: workflow-specific planning inside LangGraph

MAF submits a goal and policy; the registered graph contains planning,
execution, and internal review nodes. MAF still authorizes the workflow and
performs final external evaluation.

Use this only when graph-native planning or branching is part of the measured
benefit. Do not duplicate the same planner in both runtimes.

## Memory and context boundaries

- Chat conversation history remains in the chatbot and MAF session systems.
- Task Service stores task control state, not full conversation transcripts.
- TaskSpec contains bounded, explicit context or references with authorization.
- LangGraph checkpoints store workflow-local state only.
- Long-term semantic memory remains behind the existing memory service unless a
  clear reason justifies another store.
- Worker results return evidence references and summaries, not an unbounded copy
  of all graph messages.

This separation avoids creating three competing sources of conversational truth.

## Failure semantics

### Admission

`POST /tasks` succeeds only after the task row and admission event are committed.
The idempotency key returns the same task for retries.

### Worker crash

- lease expires;
- Task Service classifies the attempt as lost without inferring graph failure or success;
- if an external effect is ambiguous, task enters `recovery_required`;
- otherwise task enters `recovery_pending` or returns to queued under policy;
- a new fenced attempt may inspect and adopt the latest compatible graph
  checkpoint using the same workflow version;
- stale worker writes are rejected by fencing.

### Task Service crash

Workers continue only until their current lease approaches expiry. They must not
assume control-plane unavailability grants an indefinite lease. Recovery reads
canonical database state and does not infer active work from process memory.

### Database outage

Do not begin a new external side effect when the worker cannot renew its lease or
record operation intent. Prefer fail-closed execution over untracked mutation.

### Model or MCP failure

The graph classifies retryable transport/provider failures separately from
invalid input, refusal, policy denial, and ambiguous external effects. Retry
budgets are enforced across attempts by Task Service, not reset per worker.

### Cancellation

Cancellation is a desired state and durable command. A worker acknowledges it at
a safe point. If an external effect is active or outcome is ambiguous, terminal
state and result must say so. `cancelled` never means rollback.

A queued task can be cancelled transactionally without worker acknowledgement.
A safely paused task can also be cancelled by the control plane after confirming
that no lease or external operation remains active. Leased or running work uses
`cancel_requested` until the worker acknowledges or the lease expires and the
outcome is classified.

### Human interrupt

The graph checkpoint and typed interrupt are persisted before Task Service moves
the task to `waiting_input`. Resume creates a durable command. The same interrupt
cannot be answered twice unless the workflow explicitly supports revision.

## Security model

- Keep Task Service and worker APIs on loopback with no public Traefik route.
- Use separate credentials and authorization scopes for chatbot/MAF producers,
  operators, read-only clients, and workers.
- Never authorize by possession of a task or run ID.
- Bind every task to tenant/user/session identity at admission.
- Allowlist engine, workflow, workflow version, model policy, and tool profile.
- Do not accept arbitrary Python, imports, MCP URLs, model URLs, prompts, or
  environment variables in TaskSpec.
- Workers receive only the credentials required for LiteLLM, selected MCP peers,
  Task Service, and checkpoint schema.
- LangGraph workers do not mount the host root or Docker socket; host operations
  continue through Ubuntu MCP policy.
- Redact and bound task inputs, events, checkpoint state, errors, and artifacts.
- Apply per-user, per-session, per-workflow, and global concurrency quotas.
- Use operation-level approvals for future mutation graphs.

## Deployment shape

Proposed independent Compose project:

```text
task-service project
  task-api             durable control API
  langgraph-worker     one or more execution workers
  task-mcp             optional thin MCP adapter for MAF
```

For the first version, Task Service and LangGraph checkpoints can use separate
schemas and roles on the existing agent PostgreSQL server. This avoids another
database process while preserving ownership. Revisit physical isolation only if
resource contention, backup policy, or failure-domain requirements justify it.

Do not add Redis or Celery initially. PostgreSQL leases with `SKIP LOCKED`,
heartbeats, fencing, and a transactional outbox are sufficient for the expected
single-host workload. Add a broker only if measured claim latency, fan-out,
routing, or worker scale exceeds this design. If a broker is later justified,
Celery with RabbitMQ is a better fit than Redis for long-running dispatch, but
the broker remains a wake-up layer rather than canonical task state.

## Migration plan

### Phase 0: freeze and test the current contract

- Capture the exact chatbot-facing submit/status/result schemas.
- Add contract tests for duplicate submission, polling, pause/resume/cancel,
  terminal outcomes, and post-restart behavior.
- Create a migration corpus of active, paused, completed, and failed task states.

Exit criteria:

- Existing behavior is executable as tests rather than inferred from code.
- Known defects are recorded rather than accidentally preserved as requirements.

### Phase 1: Task Service shadow records

- Create Task Service tables and APIs.
- MAF continues executing tasks but mirrors admission, transitions, and events to
  Task Service under a feature flag.
- Compare Task Service state with MAF `_task` state; Task Service is not yet
  authoritative.

Exit criteria:

- State mapping is lossless for supported fields.
- No mirrored write changes user-visible behavior.
- Reconciliation reports are clean on representative tasks.

### Phase 2: Task Service authoritative, MAF legacy executor

- MAF `/tasks` facade admits into Task Service.
- A temporary MAF worker adapter leases tasks and invokes the existing
  `TaskRunner` out of process or through a narrow execution adapter.
- Chatbot still calls MAF endpoints unchanged.

Exit criteria:

- Task Service owns canonical state and controls.
- MAF restart does not lose admission or task commands.
- Lease expiry, fencing, and duplicate submission tests pass.

This phase proves extraction independently of LangGraph. It is important: moving
control plane and execution engine simultaneously makes failures hard to locate.

### Phase 3: LangGraph read-only worker

- Add the independent LangGraph worker for an allowlisted research workflow.
- Route model calls through LiteLLM and tools through curated MCP profiles.
- Persist graph checkpoints in the separate schema.
- Keep the MAF legacy executor as fallback and comparison engine.

Exit criteria:

- Matched-task quality does not regress.
- Worker and host restart recovery matrix passes.
- No state, credential, browser, or artifact crossover under concurrency.
- Task Service can dispatch by engine without changing client APIs.

### Phase 4: move chatbot polling to Task Service

- Change chatbot's configured task base URL or add an internal client adapter.
- Keep delegation initiation through MAF so MAF owns user intent and TaskSpec.
- Poll status/events from Task Service using the returned task ID instead of
  session-only lookup.

Exit criteria:

- Chatbot progress and terminal handling remain compatible.
- MAF unavailability after admission does not hide ongoing task progress.
- Authorization prevents cross-user task reads or commands.

### Phase 5: retire in-process TaskRunner

- Stop admitting new `_task` session records.
- Allow existing MAF tasks to finish or migrate only terminal/paused tasks with a
  tested conversion. Do not attempt to translate an in-flight Python coroutine.
- Remove task registry, orphan sweep, and task endpoints from MAF after the
  compatibility window.

Exit criteria:

- No active legacy tasks remain.
- Rollback window and data archival are complete.
- MAF synchronous chat and routing behavior remain healthy.

## Rollback strategy

- Feature flags select canonical task store and engine independently.
- Keep chatbot-to-MAF facade until Task Service has completed a stable canary.
- Preserve the legacy executor during Task Service extraction.
- Preserve Task Service while canarying LangGraph; engine rollback should not
  require moving canonical task data back into MAF sessions.
- Never downgrade or reinterpret LangGraph checkpoints with an older workflow
  version. Pin old workers for draining or mark tasks as requiring intervention.
- A rollback does not migrate running tasks between engines. Drain, cancel with
  honest ambiguity reporting, or let the original engine finish.

## Evaluation criteria

The proposal is successful only if extraction materially improves at least one
of these while preserving completion quality:

- restart recovery without manual orphan sweep;
- task lookup and control independent of MAF process memory;
- worker isolation and independent deployment;
- task-engine canarying or multiple producers;
- explicit leases, fencing, and retry budgets;
- object-level authorization with separate actor and subject identity;
- effect-level operation grants for mutating tools;
- node-level progress and durable interrupts;
- operational clarity and auditable state transitions.

Measure costs as well:

- additional database writes and storage;
- queue/lease latency;
- service and schema maintenance;
- model/tool overhead;
- migration complexity;
- incident response across more processes.

If the service only relocates code while MAF remains the sole producer and
operator, the result may be distributed complexity without an architectural gain.

## Required tests

### Task Service contract

- idempotent admission under concurrent duplicate requests;
- optimistic version conflict;
- legal and illegal state transitions;
- task-ID and session lookup semantics;
- event cursor ordering, pagination, and retention gaps;
- authorization for reads and commands;
- budget aggregation across attempts;
- command idempotency and acknowledgement;
- pause, resume, cancel, and retry races at every legal state;
- queued and safely paused cancellation without a worker;
- execution completion cannot transition directly to user-visible success;
- one evaluator lease at a time and stale evaluator fencing rejection;
- evaluator crash, timeout, rejection, and retry-budget exhaustion;
- terminal immutability.

### Leasing and workers

- concurrent workers claim one task once;
- lease renewal and expiry;
- stale fencing token rejection;
- worker dies before and after checkpoint;
- late result from replaced worker rejected;
- Task Service unavailable during heartbeat;
- database outage before external effect;
- retry budget exhausted;
- workflow version unavailable on resume.

### LangGraph runtime

- checkpoint conformance using supported saver;
- process/host restart at every graph node;
- parallel branch partial completion and pending writes;
- typed interrupt and duplicate resume;
- cancellation during model, MCP, and interrupt states;
- operation idempotency and ambiguous outcomes;
- local model completion, structured output, tools, streaming, and usage metadata;
- MCP auth/session expiry and reconnect;
- checkpoint retention, backup, restore, and encryption decision.

### End to end

- chat -> MAF -> Task Service -> worker -> tools -> result -> MAF evaluation -> chat;
- MAF restarts after admission;
- Task Service restarts during execution;
- worker restarts during execution;
- chatbot disconnects and reconnects;
- same session submits duplicate and distinct tasks;
- execution finishes while MAF is unavailable, then evaluation resumes after restart;
- chatbot never reports `execution_succeeded` or `evaluating` as completed;
- user cannot read or control another user's task;
- rollback to legacy engine while LangGraph tasks drain.

## Decisions still required

1. Is MAF permanently the only task producer, or should operators, schedules,
   APIs, and other agents submit work later?
2. Does MAF create a full execution plan, or only select a graph workflow and
   provide a goal?
3. Should one chat session allow multiple queued/running tasks, or preserve the
   current one-active-task invariant?
4. Are tasks expected to continue automatically after host reboot?
5. Which first graph is read-only and valuable enough to justify extraction?
6. Will mutating workflows be allowed, and which operations support idempotency?
7. What are event, task, artifact, and checkpoint retention requirements?
8. May Task Service and checkpoint schemas share the current agent PostgreSQL
   server, or is a separate failure domain required?
9. Should chatbot eventually call Task Service directly for submission, or must
   MAF always authorize and author every TaskSpec?
10. What measured load would justify adding a broker rather than PostgreSQL leases?
11. Which identity issuer and policy engine will mint service/delegation tokens
  and enforce object-level task authorization?
12. Which mutating MCP effects can validate fencing epochs or idempotent
  operation grants at the sink?

## Relationship to the subtool proposal

[The LangChain subtool proposal](langchain-agent-framework-subtool.md) keeps task
control in MAF and adds a nested child lifecycle. This proposal moves canonical
task control out of MAF entirely.

Choose the subtool design when:

- LangGraph serves one or two specialized workflows;
- MAF remains the durable parent runner;
- minimal migration is more important than framework neutrality;
- nested child progress and reconciliation are acceptable.

Choose Task Service extraction when:

- independent execution is a platform capability;
- MAF restarts must not own task recovery;
- multiple engines, producers, or workers are expected;
- leases, fencing, indexed task control, and direct task observability are worth
  a dedicated control plane.

Do not implement both canonical task lifecycles. If Task Service is adopted,
LangGraph is a worker engine, not a child task service beneath MAF's `TaskRunner`.

## Source references

Local evidence:

- `../../agent-framework-service/task_runner.py`
- `../../agent-framework-service/app.py`
- `../../agent-framework-service/postgres_store.py`
- `../../agent-framework-service/session_service.py`
- `../../agent-framework-service/pipeline.py`
- `../../agent-framework-service/docker-compose.yml`
- `../../chatbot/lib/ai/tools/delegate-agent-framework.ts`
- `../architecture-summary.md`
- `langchain-agent-framework-subtool.md`
- `langchain-subtool-poc-checklist.md`

Framework references remain listed in the subtool proposal. The central
LangGraph facts relevant here are persistent checkpointers, replay from
super-step boundaries, pending writes, typed interrupts, and the requirement
for idempotent external effects.