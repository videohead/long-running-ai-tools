# Task Service Authorization, Fencing, and Queue Options

Status: **Reference — Gateway authorization is partially implemented; stale
worker and mutating-effect fencing remain unproven**

Last reviewed: 2026-12-08

See [Hatchet Adoption Plan](hatchet-adoption-plan.md). Apply these requirements
to Task Gateway, Hatchet credentials, worker reassignment, and MCP effect grants.

This document extends
[Task Service with an independent LangGraph runtime](task-service-langgraph-runtime.md).
It defines the controls that a generic task queue does not provide: principal
identity, object-level authorization, durable commands, fencing, and external
effect authorization.

## Recommendation

1. Keep PostgreSQL Task Service records as the source of truth.
2. Enforce authentication and authorization at every Task Service API boundary.
3. Issue a monotonically increasing fencing epoch whenever execution ownership
   changes, and reject every stale attempt-owned write.
4. Extend fencing to mutating MCP effects through short-lived operation grants;
   database fencing alone cannot stop a stale worker from changing the host.
5. Start with PostgreSQL leasing and `LISTEN/NOTIFY` or bounded polling.
6. Add a broker only after measured queue pressure or routing needs justify it.
7. If Celery is adopted, use it as a delivery/wake-up adapter. A Celery message
   carries only a task/attempt reference and expected epoch; the worker must
   still authenticate to Task Service and acquire/validate execution ownership.

## Why a queue is not the task system

A broker answers, "which worker should receive a message?" It does not safely
answer:

- who may create, read, cancel, resume, or retry this user's task;
- which workflow, model, and tool policy the caller may request;
- whether a worker is still the current owner after a partition;
- whether an external effect has already committed;
- whether execution output passed final evaluation;
- which task/event retention and audit policy applies;
- whether a terminal result is visible to the current user.

Those decisions remain transactional Task Service responsibilities regardless
of broker choice.

## Principal model

Every request has both an **actor** and, when acting for a user, a **subject**.

- Actor: the authenticated service or human making the API call.
- Subject: the user/tenant whose authority and data scope are being exercised.

Examples:

| Request | Actor | Subject |
| --- | --- | --- |
| Chat delegation | `agent-framework` service | authenticated chatbot user |
| User polls status | `chatbot` service | authenticated chatbot user |
| Worker heartbeat | `langgraph-worker:<instance>` | none; constrained by lease |
| Evaluation | `agent-framework-evaluator` | task owner |
| Operator retry | named operator identity | task owner, recorded as delegated admin action |

Never read actor or subject identity from `TaskSpec.input`, model output, MCP
arguments, or unsigned headers. The authenticated edge constructs identity
context after verifying the session or service credential.

## Authentication architecture

The current chatbot authentication proves a user session, while current MCP
bridges largely use shared bearer keys. Neither is sufficient by itself for a
multi-principal Task Service.

Recommended phases:

### Initial single-host deployment

- Give `chatbot`, MAF producer, MAF evaluator, Task MCP adapter, and LangGraph
  worker separate random service credentials mounted from distinct secret files.
- Store only credential hashes and metadata server-side.
- Authenticate user-facing calls at the chatbot, then have the chatbot/MAF send
  a server-generated delegation assertion containing the verified user ID.
- Sign the assertion with the calling service credential or exchange it for a
  short-lived Task Service token.
- Do not reuse one MCP mesh bearer key as a universal Task Service credential.

### Preferred mature design

Use short-lived JWT access tokens from an internal issuer or standards-compliant
identity provider. Validate at least:

- signature and permitted algorithm;
- `iss`, `aud`, `sub`, and actor/client identity;
- `iat`, `nbf`, and short `exp` with bounded clock skew;
- unique `jti` where replay resistance is required;
- scopes/roles and tenant binding;
- key ID against a rotatable key set;
- optional proof-of-possession or mTLS binding for workers.

Do not simply reuse the current user JWT unchanged. It currently carries only a
limited subject identity and does not establish service actor, audience, tenant,
or granular task permissions.

## Authorization model

Use deny-by-default policy combining role/scopes with resource attributes.
Authorization must run after authentication and after loading enough canonical
resource data to decide ownership.

### Suggested permissions

- `task:create`
- `task:read:own`
- `task:read:any`
- `task:command:own`
- `task:command:any`
- `task:event:read:own`
- `task:artifact:read:own`
- `worker:claim`
- `worker:heartbeat`
- `worker:event:append`
- `worker:result:write`
- `evaluator:claim`
- `evaluator:verdict:write`
- `task:admin`

### Resource attributes

- tenant and owner user ID;
- originating session and chat ownership;
- workflow, engine, workflow version, and tool profile;
- task sensitivity/classification;
- current state and expected object version;
- requested command and interrupt schema;
- assigned worker/evaluator identity and current attempt;
- artifact classification;
- parent/child relationship.

### Policy examples

| Principal | Allowed | Explicitly denied |
| --- | --- | --- |
| Chatbot | Read and command tasks for the authenticated owner | Worker/evaluator APIs, cross-user access |
| MAF producer | Create allowlisted workflows for delegated subject; read created task | Arbitrary workflow/tool profile, direct worker completion |
| LangGraph worker | Claim compatible workflows; mutate only current leased attempt | User commands, other attempts, final verified success |
| MAF evaluator | Claim execution-complete tasks and write verdict for evaluation lease | Graph checkpoints, execution result rewrite |
| Operator | Policy-scoped diagnostics and selected commands | Silent impersonation; every delegated action must be audited |

### Workflow and capability authorization

Task creation policy intersects three sets:

$$
\text{effective capabilities} =
\text{subject entitlement} \cap
\text{producer entitlement} \cap
\text{workflow allowlist} \cap
\text{server limits}
$$

The producer cannot grant a workflow, model, tool profile, budget, or approval
mode that either actor or subject lacks. Worker registration also restricts
which workflow versions a worker identity may claim.

## Preventing confused-deputy failures

MAF and workers are powerful deputies. Protect them from using their own broad
service authority on behalf of an unprivileged subject.

- Carry actor and subject separately through Task Service and audit events.
- Bind TaskSpec and all child tasks to the original tenant/subject.
- Re-authorize context and artifact references when dereferenced, not only when
  the task is created.
- Never let a model choose tenant, owner, credential, service scope, tool policy,
  MCP endpoint, or model base URL.
- Require explicit elevation/approval records for capabilities not present in
  the original task grant.
- Re-check authorization after long waits when group membership, account state,
  or approvals may have changed.

## Fencing token design

Use two related values:

- **Lease secret:** high-entropy opaque token proving possession of the current
  lease. Store only its hash in Task Service.
- **Fencing epoch:** monotonically increasing integer for the task execution or
  protected resource. It establishes ordering between owners.

Issue both atomically when assigning or reassigning an attempt. Heartbeat extends
expiry but never changes the epoch. Retry/reassignment increments the epoch.

Fencing applies to **Task Service authority**, not to the mere ability to write
a LangGraph checkpoint. Checkpoints are worker execution state and may outlive an
attempt. A stale worker reaching graph `END` still cannot commit task completion,
and a new attempt may adopt a compatible checkpoint without inheriting the old
attempt's lease or permissions.

Example claim response:

```json
{
  "task_id": "...",
  "attempt_id": "...",
  "lease_token": "opaque-secret",
  "fence_epoch": 17,
  "lease_expires_at": "...",
  "task_version": 42
}
```

The epoch must come from a database-serialized update, such as incrementing a
task-owned `execution_epoch` under row lock. Do not derive it from wall-clock
time, worker counters, UUID ordering, or broker delivery count.

## Enforcing the fence in Task Service

Every attempt-owned mutation requires:

- authenticated worker identity;
- `task_id` and `attempt_id`;
- lease secret verified in constant time against its hash;
- exact fencing epoch;
- unexpired lease according to database time;
- matching assigned worker and legal task state;
- optimistic task version where the operation also changes control state.

Conceptual conditional update:

```sql
UPDATE task_attempts
SET heartbeat_at = clock_timestamp(),
    lease_expires_at = clock_timestamp() + :extension
WHERE attempt_id = :attempt_id
  AND task_id = :task_id
  AND worker_id = :authenticated_worker
  AND lease_token_hash = :submitted_token_hash
  AND fence_epoch = :submitted_epoch
  AND lease_expires_at > clock_timestamp()
  AND status IN ('leased', 'running');
```

Zero updated rows means ownership is invalid. Return a specific `409 stale_lease`
or `412 fence_rejected`; the worker must stop before any further model or tool
call. Do not turn fence rejection into an automatic retry by the stale process.

Apply equivalent checks to:

- heartbeat and running transition;
- event append attributed to an active attempt;
- interrupt publication;
- budget consumption;
- operation-intent creation;
- execution result/failure commit;
- checkpoint-reference updates;
- artifact registration.

Evaluator leases need an independent `evaluation_epoch` and credential. An
execution worker fence never authorizes writing the final verdict.

## Fencing external effects

Task Service can reject stale database writes, but it cannot stop a stale worker
from calling Ubuntu MCP or another side-effecting service unless the sink also
participates.

For mutating tools, require a short-lived **operation grant** issued by Task
Service after policy and fence validation:

```json
{
  "operation_id": "...",
  "task_id": "...",
  "attempt_id": "...",
  "fence_epoch": 17,
  "tool": "ubuntu.write_file",
  "resource": "/opt/project/file",
  "input_digest": "sha256:...",
  "expires_at": "...",
  "nonce": "..."
}
```

The grant is signed or referenced by an opaque one-time token. The MCP policy
gateway verifies it immediately before the effect and atomically records or
checks the operation key. For resources with repeated ownership, the sink stores
the highest accepted epoch and rejects lower epochs.

If an existing MCP server cannot validate grants/fences, classify it as
**unfenced**:

- permit only read-only operations during initial rollout;
- require idempotent operation keys and post-effect reconciliation for mutation;
- never claim exactly-once semantics;
- mark crash-window outcomes as `unknown` and require review rather than blind
  retry.

This is the practical limit of fencing: every protected effect sink must enforce
the ordering token or expose an idempotent conditional operation.

## Authorization and fencing order

For each control-plane request:

1. Authenticate actor.
2. Parse and size-limit request.
3. Load canonical task/attempt/resource.
4. Authorize actor + subject + action + resource attributes.
5. Validate object version and, for attempt-owned operations, lease and fence.
6. Execute one database transaction for state change and audit event.
7. Return only fields authorized for that principal.

Authentication success never bypasses object authorization. Fencing success
never grants a scope the worker identity lacks.

## Audit requirements

Record allow and deny decisions for sensitive actions with:

- request and trace ID;
- actor and subject IDs;
- action and resource ID/type;
- policy version and matched rule/reason code;
- task/attempt/object version and fence epoch;
- command or operation ID;
- outcome and timestamp;
- originating service and network peer.

Do not log bearer tokens, lease secrets, full user prompts, browser cookies, or
unbounded tool arguments/results.

## Does Celery make sense?

### What Celery would add

- mature worker process management and concurrency pools;
- broker-based wake-up and routing by queue;
- retries/backoff, rate limits, time limits, monitoring events, and Flower;
- RabbitMQ/Redis/SQS and other transport integrations;
- operational familiarity for conventional short and medium Python jobs.

### What Celery would not add

- canonical object-level task authorization;
- tenant/user ownership;
- fencing tokens accepted by Task Service or MCP effect sinks;
- exactly-once execution or exactly-once effects;
- LangGraph graph checkpoints and interrupt semantics;
- trustworthy cancellation/rollback of in-flight host effects;
- a stable framework-neutral user-facing task state machine.

Celery documents at-least-once hazards directly: with late acknowledgement a
worker crash can execute a task more than once. Worker-loss requeue/retry options
can create message loops. Revocation is broadcast and often memory-backed, and
terminating a running task kills a worker process rather than transactionally
cancelling the effect. These are acceptable delivery semantics only when the
Task Service fence and idempotency model remain authoritative.

## Safe Celery integration pattern

Use Celery for **dispatch**, not for canonical state or workflow orchestration:

1. Task Service commits task admission or a newly runnable transition.
2. In the same transaction, it writes an outbox row containing task ID, engine,
   workflow version, and dispatch generation.
3. An outbox publisher sends a small Celery message after commit.
4. A Celery worker receives the message and asks Task Service to claim the task.
5. Task Service returns a fresh lease secret and fencing epoch, or says the
   message is stale/no longer runnable.
6. The worker runs LangGraph and updates Task Service through fenced APIs.
7. Broker acknowledgement means only "dispatch message handled," never "user
   task succeeded."

Messages must not contain full prompts, credentials, arbitrary code, checkpoint
state, or authority-bearing user claims. They are hints of the form:

```json
{
  "task_id": "...",
  "dispatch_generation": 4,
  "engine": "langgraph",
  "workflow": "research_v1",
  "workflow_version": "1.0.0"
}
```

Duplicate, delayed, and out-of-order messages are harmless because claim is a
conditional Task Service transaction.

## Celery configuration constraints if adopted

- Pin Celery and Kombu versions.
- Accept JSON only; do not enable pickle or YAML for task messages.
- Restrict broker credentials, networks, virtual host/database, and queue
  permissions to the dispatch role.
- Use TLS or a local Unix/private network transport with authenticated peers.
- Disable worker remote control unless there is a reviewed operational need.
- Route long graph dispatches to dedicated workers; do not mix with short jobs.
- Use prefetch 1 for long jobs and bounded worker concurrency.
- Use publisher confirmation with RabbitMQ.
- Treat `acks_late`, worker-loss retry, hard time limits, and terminate/revoke as
  delivery/process controls, not correctness controls.
- Do not use Celery's result backend as Task Service state or final evaluation.
- Do not use Canvas as a second workflow engine around LangGraph.
- Keep Task Service retry budgets authoritative; avoid independent unbounded
  Celery retries.
- Reconcile the outbox and runnable Task Service rows periodically so a lost
  broker message cannot strand work.

## Broker choice

### PostgreSQL lease queue: recommended initially

Best when:

- deployment remains one host with low/moderate concurrency;
- PostgreSQL is already required and highly available enough for the platform;
- task latency of bounded polling or `LISTEN/NOTIFY` is acceptable;
- minimizing operational components matters.

The Task Service already needs transactional leases and fencing. Polling the
same database avoids a dual-write delivery problem.

### RabbitMQ + Celery: preferred broker option if thresholds are crossed

Best when:

- many worker processes or hosts need efficient push delivery;
- queue routing, priorities, backpressure, and operational worker tooling are
  measured needs;
- the team accepts another durable service and its runbooks.

Prefer durable/quorum queues where appropriate, publisher confirms, explicit
dead-letter policy, dedicated virtual hosts/users, and small messages. Fencing
and Task Service authorization still apply.

### Redis + Celery: not preferred for multi-hour graph dispatch

Redis is convenient and fast, but its transport emulates acknowledgement with
an unacknowledged set and visibility timeout. The default timeout is one hour;
jobs that exceed it can be redelivered and execute concurrently unless tuned.
A long timeout delays recovery after worker loss. Durability depends on Redis
persistence and no-eviction configuration. This is an awkward fit for the
expected multi-hour task profile.

Redis remains reasonable for short, idempotent jobs or if it is already operated
reliably, but it should not be introduced solely for this architecture.

### PostgreSQL PGMQ or a thin native queue

Worth evaluating only if push-style queue semantics are desired while retaining
PostgreSQL operational consolidation. It still does not replace Task Service
authz/fencing, and adding Celery over PostgreSQL may be more complexity than the
direct `SKIP LOCKED` lease design.

## Adoption thresholds for a broker

Do not add Celery based on anticipated scale alone. Revisit when measurements
show one or more of:

- database claim polling or notifications cannot meet queue-latency SLO;
- hundreds or thousands of runnable tasks cause material Task DB contention;
- workers span hosts and need richer routing/backpressure;
- multiple execution pools require independent queue priorities;
- Task Service API claim traffic becomes a meaningful bottleneck;
- broker-based operational tooling materially reduces support cost;
- scheduled/periodic dispatch becomes a major requirement.

Even then, compare Celery/RabbitMQ with a thinner broker consumer that still uses
the Task Service worker API. Celery is valuable when its worker ecosystem is
needed, not merely because a queue exists.

## Required security and correctness tests

### Authentication and authorization

- missing, malformed, expired, wrong-audience, and wrong-issuer tokens;
- service credential rotation and immediate revocation path;
- user A cannot read, command, or infer existence of user B's task;
- producer cannot request unauthorized workflow, model, tool profile, or budget;
- worker cannot claim unsupported workflow or another tenant partition;
- worker cannot call evaluator endpoints;
- evaluator cannot rewrite execution output/checkpoints;
- operator actions preserve actor and subject in audit;
- context/artifact references are re-authorized on dereference;
- policy change during `waiting_input` is enforced on resume.

### Fencing

- stale heartbeat/event/result/checkpoint/artifact writes rejected;
- old worker wakes after lease reassignment and is fenced immediately;
- expired worker checkpoints successfully, crashes before reporting, and a new
  attempt adopts that checkpoint without accepting stale completion;
- expired worker reaches graph `END` after reassignment and its result is rejected;
- checkpoint compatibility or effect ambiguity routes to `recovery_required`;
- heartbeat extends expiry without changing epoch;
- retry/reassignment increments epoch atomically;
- stale evaluator verdict rejected;
- stale operation grant rejected by participating MCP gateway;
- duplicate operation grant/token cannot commit twice;
- database outage prevents new mutating effect;
- unfenced sink crash window becomes `unknown`, not silently retried.

### Queue and Celery

- duplicate and out-of-order dispatch messages;
- outbox publish fails before/after broker acceptance;
- broker outage and recovery;
- worker loses broker connection while graph is running;
- worker dies before and after Task Service claim;
- Redis visibility timeout redelivery test if Redis is evaluated;
- RabbitMQ publisher-confirm and dead-letter behavior if RabbitMQ is evaluated;
- revoke/terminate does not bypass Task Service terminal state;
- Celery reports `SUCCESS` but Task Service evaluation is pending;
- compromised broker message cannot grant task or tool authority.

## Decision

For the current single-host architecture, implement Task Service authorization
and database fencing first and retain PostgreSQL leasing. Design a transactional
outbox so a broker can be added without changing canonical semantics.

Do not make Celery a prerequisite for the first LangGraph worker. Add
Celery with RabbitMQ later only if measured dispatch/routing requirements justify
the operational cost. Avoid Redis as the broker for multi-hour graph execution
unless its visibility, persistence, eviction, and recovery tradeoffs are
explicitly accepted and tested.

## References

- [Task Service proposal](task-service-langgraph-runtime.md)
- [Celery tasks](https://docs.celeryq.dev/en/stable/userguide/tasks.html)
- [Celery workers](https://docs.celeryq.dev/en/stable/userguide/workers.html)
- [Celery calling API](https://docs.celeryq.dev/en/stable/userguide/calling.html)
- [Celery Canvas](https://docs.celeryq.dev/en/stable/userguide/canvas.html)
- [Celery brokers and backends](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/index.html)
- [Celery Redis transport](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)
- [Celery security](https://docs.celeryq.dev/en/stable/userguide/security.html)
- [Celery configuration](https://docs.celeryq.dev/en/stable/userguide/configuration.html)