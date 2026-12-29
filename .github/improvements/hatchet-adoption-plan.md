# Hatchet Adoption Plan for Durable Agent Tasks

Status: **Partial — managed, operator-gated cutover; full-capability migration
and production gates pending**

Decision date: 2026-12-08

Implementation sequencing and estimates are defined in
[Hatchet Implementation Roadmap](hatchet-implementation-roadmap.md).

Implemented on 2026-12-08 as separate `hatchet-control` and `task-platform`
Compose projects. The spike has authenticated scoped tokens, Hatchet-native and
LangGraph execution engines, a dedicated checkpoint database, correlated stage
timelines, structured lifecycle logs, normalized failure classification, and
restart persistence. A loopback-only Task Gateway now adds actor/subject object
authorization, subject-scoped idempotency, durable platform-to-Hatchet mapping,
status/event projection, cancellation auditing, and root-stack lifecycle
management. The configured platform operator is connected to chatbot/MAF
admission through the `/platform/tasks` adapter, and the live Gateway has
persisted and evaluated tasks. This is only a constrained capability cutover:
the worker executes `normalize_v1`, not the existing host/browser workflow.
Production-wide admission, capability-aware routing, and a general user-facing
cutover remain pending.

The complete traceable vertical slice passes a nine-boundary failure matrix:
HTTP authentication, object policy, idempotency, Gateway database, Hatchet
admission, worker availability, execution engine, LangGraph checkpoint store,
and post-admission mapping persistence. The matrix found and corrected an orphan
run risk through a two-phase admission journal plus Hatchet idempotency.
Stale-worker reassignment after process loss remains a separate pending gate.

## Decision

Adopt self-hosted Hatchet as the durable task control plane for chat-initiated
agent work instead of building a custom Task Service.

Keep these existing responsibilities:

- Chatbot authenticates users and initiates delegation through MAF.
- Microsoft Agent Framework interprets user intent, selects/constructs an
  allowlisted workflow request, handles conversational interaction, and performs
  final evaluation.
- LiteLLM remains the model gateway.
- Browser and Ubuntu MCP remain the capability services.
- The existing memory service remains semantic memory.

Add these responsibilities:

- Hatchet owns workflow admission, run IDs, durable run/task state, dispatch,
  retries, worker registration/heartbeats, cancellation, waits, concurrency,
  rate limits, events, and operational UI.
- A Python Hatchet worker hosts the selected execution adapter.
- LangGraph owns graph-local execution checkpoints and node routing only where
  it provides measured value.
- A thin Task Gateway maps authenticated chatbot/MAF identity to Hatchet tenant,
  run metadata, capabilities, and user-level ownership policy.

Do not also build the proposed custom Task Service lifecycle. Keep its documents
as an acceptance contract and source of security/recovery tests.

## Why Hatchet

Hatchet already implements most expensive parts of the proposed control plane:

- PostgreSQL-backed durable tasks and run history;
- independent API/engine and workers;
- Python SDK and async workers;
- worker slots, heartbeats, reassignment, retries, backoff, timeouts, priorities,
  rate limits, and concurrency policies;
- cancellation, replay, schedules, event waits, and durable sleeps;
- durable tasks for agentic loops and human-in-the-loop waits;
- tenant roles and capability-scoped API tokens;
- run-bound authorization context in current source;
- dashboard, logs, metrics, and OpenTelemetry;
- MIT licensing and self-hosting;
- PostgreSQL-only Hatchet Lite option for development and low volume, with
  RabbitMQ optional for higher-throughput deployments.

This avoids reimplementing a queue engine, worker registry, scheduling, retries,
UI, API tokens, and most task state transitions.

## Architectural invariant

Hatchet run/task state, LangGraph checkpoint state, and MAF evaluation state are
separate:

- Hatchet determines whether a run/task is admitted, assigned, waiting,
  cancelled, failed, or completed in its runtime.
- LangGraph checkpoints determine where graph execution can resume.
- MAF evaluation determines whether execution evidence satisfies the user's
  request.

The integration must prevent Hatchet worker completion from becoming a
user-visible success until the MAF evaluator task has returned an accepted
verdict. Model narration is not completion evidence.

## Target architecture

```mermaid
flowchart LR
    User[User] --> Chat[Chatbot]
    Chat -->|delegate| MAF[Microsoft Agent Framework]
    MAF -->|authorized trigger| Gateway[Task Gateway]
    Gateway --> Hatchet[Hatchet control plane]
    Hatchet --> HatchetDB[(Hatchet PostgreSQL)]

    Hatchet -->|assign task| Worker[Python Hatchet worker]
    Worker --> Graph[LangGraph adapter]
    Graph --> GraphDB[(LangGraph checkpoints)]
    Graph --> LiteLLM[LiteLLM]
    Graph --> Browser[Browser MCP]
    Graph --> Ubuntu[Ubuntu MCP]

    Hatchet -->|evaluation task| Evaluator[MAF evaluator worker]
    Evaluator --> Hatchet
    Hatchet --> Gateway
    Gateway --> Chat
```

## Hatchet workflow shape

Use one registered workflow for the first read-only research use case.

```mermaid
flowchart TD
    Start --> Execute[Execute LangGraph attempt]
    Execute --> WaitInput{Needs user input?}
    WaitInput -->|yes| EventWait[Durable wait for scoped user event]
    EventWait --> Execute
    WaitInput -->|no| Evaluate[MAF evidence evaluation task]
    Evaluate --> Verdict{Accepted?}
    Verdict -->|yes| Complete[Return verified result]
    Verdict -->|partial/retryable| Execute
    Verdict -->|no| Fail[Return verified failure]
```

Recommended division:

- Hatchet durable parent task performs only deterministic durable-context
  operations: spawn child tasks, wait for children/events, and branch on recorded
  outputs.
- A child Hatchet task advances LangGraph until it reaches completion, interrupt,
  or a bounded yield point.
- External model, browser, filesystem, and system calls occur in child tasks or
  LangGraph nodes designed for replay safety, never as uncheckpointed side
  effects inside the Hatchet durable parent.
- MAF evaluation is a distinct Hatchet task and its output is part of the durable
  event history before the parent returns.

## Deployment choice

### Proof of concept

Use Hatchet Lite with PostgreSQL message queue:

- one pinned `hatchet-lite` image;
- a dedicated Hatchet database or schema/role on a PostgreSQL server;
- loopback-only API/dashboard and gRPC ports;
- authentication enabled;
- default admin credentials replaced before first start;
- `SERVER_AUTH_SET_EMAIL_VERIFIED` disabled;
- gRPC TLS/insecure setting chosen explicitly for loopback-only evaluation;
- separate capability-scoped tokens for Task Gateway and worker;
- image signatures and SBOM attestations verified before use.

Hatchet Lite is documented for development and low-volume use. It is appropriate
for the spike, not an automatic production selection.

### Production decision after spike

Choose between:

1. Hatchet Lite with PostgreSQL queue for low-volume single-host production, if
   recovery and load tests pass and maintainers' support posture is acceptable.
2. Full Hatchet Compose with engine/dashboard/PostgreSQL and PostgreSQL message
   queue, retaining minimal infrastructure.
3. Full Hatchet with RabbitMQ only if measured dispatch throughput, routing, or
   latency justifies the extra service.

Do not use floating `latest` tags. Pin immutable image versions/digests and keep
database migrations explicit.

## Identity and authorization

Hatchet's tenant token capabilities are useful but do not by themselves encode
the platform's chatbot actor/subject split.

### Hatchet tenant

Start with one private tenant for this platform. Do not expose Hatchet directly
to chatbot users. Only Task Gateway, MAF evaluator, operators, and workers receive
Hatchet credentials.

### Service tokens

- Task Gateway: minimum run-trigger/read/cancel/event capabilities.
- Execution worker: Hatchet `worker` capability only.
- Evaluator worker: worker capability, registered only for evaluation tasks.
- Operator token: separate short-lived/admin workflow; not mounted into workers.
- Dashboard users: named human accounts and least-privilege roles.

### User ownership

Task Gateway validates the chatbot/MAF service identity and signed user
delegation, then writes immutable run metadata:

- tenant/subject user ID;
- chat/session ID;
- platform run ID;
- MAF request/evaluation correlation ID;
- workflow and tool policy profile;
- data classification.

Every Task Gateway status, event, cancel, resume, and result request filters by
this ownership metadata. Hatchet run IDs are identifiers, not authorization.

Do not expose a broad Hatchet API token to the chatbot or model. Do not put
tokens in Hatchet task input, LangGraph state, logs, or artifacts.

## LangGraph relationship

The proof must establish one durable owner at each level:

- Hatchet owns run admission, assignment, waits, retries, and terminal workflow
  state.
- LangGraph owns graph-local checkpoints and progress between nodes.
- Task Gateway/MAF owns user-visible result authorization and interpretation.

Avoid running an unbounded LangGraph graph as one ordinary Hatchet task. Instead,
make graph advancement bounded and restartable:

1. Child receives Hatchet workflow/task run IDs and a graph thread ID.
2. It loads or creates the LangGraph checkpoint thread.
3. It advances to completion, interrupt, or an explicit bounded yield.
4. It returns a structured output containing checkpoint reference, status,
   evidence, budget use, and any typed interrupt.
5. The durable parent records that child result, then waits or continues.

If Hatchet durable tasks can fully express the target workflow without
LangGraph, compare that simpler option. Do not retain LangGraph merely because it
was the original idea.

## Fencing and stale-worker proof

Hatchet reassigns tasks when workers stop heartbeating or do not acknowledge
assignments, and current SDKs expose a maximum reassignment count. Current source
also contains duplicate-assignment protections and ownership checks.

The public evidence reviewed does not yet prove an effect-sink fencing epoch
available to task code. Before mutation workflows, prove or implement:

1. Worker A receives an assignment and checkpoint reference.
2. Worker A loses connectivity long enough for Hatchet to reassign.
3. Worker B resumes the same logical work and becomes current.
4. Worker A returns and submits late success/failure/output.
5. Hatchet or an adapter rejects A's stale completion.
6. A mock external effect gateway rejects A's stale operation grant.

For the read-only spike, steps 1-5 are mandatory. Before host mutation, step 6
is mandatory.

If Hatchet does not expose a usable assignment generation/fence:

- add a narrow Task Gateway ownership table keyed by Hatchet task run ID;
- issue a monotonic effect epoch when an execution child starts/restarts;
- require current epoch for operation grants to mutating MCP tools;
- do not duplicate Hatchet's whole task lifecycle or status model;
- keep the shim limited to external-effect authorization and MAF evaluation
  gating.

## User input and approvals

Use Hatchet durable event waits with a scoped event key/expression. Task Gateway
is the only event publisher for user responses.

The event payload includes:

- Hatchet workflow run ID;
- interrupt/request ID;
- subject user ID and session ID;
- typed response;
- Task Gateway authorization/audit metadata.

Use lookback windows/scopes where necessary to close the race between publishing
an answer and establishing the wait. A resume event is idempotent per interrupt
ID and cannot be replayed for another user's run.

## MAF evaluation gate

Register MAF evaluation as a separate Hatchet task. The evaluator receives only
the plan/acceptance criteria and bounded evidence/result envelope.

It returns:

```json
{
  "verdict": "PASS|PARTIAL|FAIL",
  "summary": "...",
  "missing_evidence": [],
  "retryable": false
}
```

The durable parent returns success only after this output is recorded. If MAF is
unavailable, Hatchet holds/retries the evaluation task according to policy; the
run is not presented as complete to the chatbot.

## Stable platform adapter

Keep a Task Gateway API independent of Hatchet SDK types:

- `POST /v1/tasks`
- `GET /v1/tasks/{platform_task_id}`
- `GET /v1/tasks/{platform_task_id}/events`
- `POST /v1/tasks/{platform_task_id}/commands`

The gateway maps `platform_task_id` to Hatchet workflow run ID and enforces user
ownership. This preserves the chatbot contract and allows Hatchet replacement
without exposing its raw API throughout the platform.

Do not recreate Hatchet's queue or event history in the gateway. Persist only:

- platform-to-Hatchet ID mapping;
- immutable ownership and policy metadata;
- idempotency key;
- optional effect-fencing epoch/grants;
- MAF evaluation correlation;
- audit decisions.

## Proof-of-concept gates

### Gate 1: deployment and security

- Hatchet images pinned and signatures/SBOM verified.
- Authenticated Hatchet Lite starts on loopback only.
- Default credentials and insecure development flags removed.
- Separate least-privilege Gateway and worker tokens work.
- Unauthorized and cross-capability calls fail.
- Database backup/restore and migration procedure documented.

### Gate 2: ordinary run lifecycle

- MAF triggers through Task Gateway with an idempotency key.
- Duplicate trigger returns the same platform/Hatchet run.
- Worker receives typed input and returns structured output.
- Status/events/cancel flow through Gateway without exposing Hatchet tokens.
- Run IDs correlate with chatbot, MAF, LiteLLM, and MCP traces.

### Gate 3: LangGraph checkpoint separation

- Worker checkpoints graph progress independently of Hatchet run state.
- Crash after graph checkpoint but before child completion is recoverable.
- New assignment adopts compatible checkpoint under a new execution identity.
- Old worker's late result is rejected.
- Hatchet UI and Gateway status remain truthful throughout recovery.

### Gate 4: durable interaction

- Durable parent evicts while waiting for a scoped user event.
- User response survives worker and Hatchet process restarts.
- Duplicate/wrong-user/wrong-interrupt events are rejected.
- Eviction is not mistaken for cancellation.

### Gate 5: evaluation

- Execution evidence is recorded before MAF evaluation.
- MAF outage leaves run waiting/retrying, not falsely successful.
- PASS/PARTIAL/FAIL maps correctly to platform result semantics.
- Chatbot never claims completion before evaluation output exists.

### Gate 6: load and operations

- Expected concurrent runs stay within worker slots and database budget.
- Shutdown drains active tasks without premature reassignment.
- Database outage pauses unsafe reassignment or yields known behavior.
- Retention, replay, cancellation, and manual intervention runbooks pass.
- Hatchet Lite versus full deployment decision is recorded from measurements.

## Initial workflow

Use read-only multi-source architecture research:

- Browser MCP navigation/extraction;
- safe local documentation reads;
- parallel source collection if useful;
- evidence synthesis;
- MAF evaluation;
- no filesystem writes, Docker control, package installation, or authenticated
  browser-state mutation.

This exercises durability without external-effect ambiguity.

## Migration from current MAF TaskRunner

### Phase 0: baseline

- Freeze current `/tasks` contract tests and representative task corpus.
- Capture quality, latency, calls, tokens, failures, and restart behavior.

### Phase 1: isolated Hatchet spike

- New Compose project, not yet in `scripts/stack`.
- Hatchet Lite + dedicated PostgreSQL database/schema.
- One Python worker and one read-only workflow.
- Manual/operator triggers only.

### Phase 2: Task Gateway and MAF trigger

- MAF creates TaskSpec and calls Gateway.
- Gateway triggers Hatchet and exposes compatibility status.
- Chatbot remains on existing MAF path during shadow testing.

### Phase 3: chatbot canary

- Explicit workflow hint or feature flag routes selected research tasks to
  Hatchet.
- Legacy MAF `TaskRunner` remains fallback for new tasks, not a parent lifecycle.
- Compare matched tasks and recovery matrix.

### Phase 4: canonical cutover

- Hatchet becomes canonical for new long-running tasks.
- Existing MAF tasks drain; do not migrate running coroutines.
- Chatbot polls Gateway by platform task ID.
- Remove MAF task registry/endpoints only after compatibility window.

### Phase 5: mutation decision

- Implement/validate effect fencing and operation grants.
- Add one narrowly scoped idempotent mutation workflow only after approval.

## Rollback

- Feature flag routes new work back to legacy MAF TaskRunner.
- Existing Hatchet runs drain in Hatchet; never transfer running work between
  engines.
- Gateway mapping remains readable during rollback.
- Keep Hatchet database backups until all canary runs and audit retention expire.
- Removing Hatchet must not alter synchronous MAF chat or existing MCP peers.

## Decision record

Accepted:

- Hatchet as selected durable task control-plane direction.
- PostgreSQL-first Hatchet Lite spike.
- MAF as task author and final evaluator.
- Task Gateway for platform user ownership and stable API.
- LangGraph only where the spike proves value.

Not yet accepted:

- production Hatchet Lite versus full engine deployment;
- RabbitMQ;
- host-mutating workflows;
- direct chatbot access to Hatchet;
- Hatchet as identity provider;
- nested long-running LangGraph execution without bounded advancement;
- a custom fencing shim until Hatchet's stale assignment semantics are tested.

## References

- [Hatchet repository](https://github.com/hatchet-dev/hatchet)
- [Hatchet documentation](https://docs.hatchet.run/home)
- [Hatchet Lite](https://docs.hatchet.run/self-hosting/hatchet-lite)
- [Hatchet Compose](https://docs.hatchet.run/self-hosting/docker-compose)
- [Hatchet tasks](https://docs.hatchet.run/v1/tasks)
- [Hatchet durable tasks](https://docs.hatchet.run/v1/durable-tasks)
- [Hatchet durable event waits](https://docs.hatchet.run/v1/durable-event-waits)
- [Hatchet cancellation](https://docs.hatchet.run/v1/cancellation)
- [Hatchet API token capabilities](https://docs.hatchet.run/home/api-tokens)
- [Hatchet OpenTelemetry](https://docs.hatchet.run/v1/opentelemetry)
- [Technology evaluation and accepted decision](../../docs/decisions/hatchet-task-runtime-selection.md)
- [Superseded custom Task Service proposal](task-service-langgraph-runtime.md)
- [Security acceptance contract](task-service-authz-fencing-and-queues.md)