# Existing Task Service and Durable Runtime Projects

Status: **Accepted decision — Hatchet selected for proof of concept**

This is a completed decision record. Active implementation gaps remain tracked
in the current architecture baseline and partial proposals.

Last reviewed: 2026-12-08

Decision outcome: proceed with the
[Hatchet Adoption Plan](../../.github/improvements/hatchet-adoption-plan.md).

## Executive recommendation

There are existing projects that cover substantial parts of the proposed Task
Service. The best candidate to evaluate before building is **Hatchet**.

Hatchet is the closest match because it is MIT licensed, self-hostable, built on
PostgreSQL, has a separate control plane and workers, supports Python, durable
tasks, worker heartbeats and reassignment, retries, scheduling, cancellation,
concurrency/rate limits, multi-tenancy, API-token capabilities, and a monitoring
UI. It may replace most of the proposed Task Service and dispatch layer.

Do not assume it already satisfies the full design. The required proof points
are:

- stale-worker result rejection after task reassignment;
- an ordering/fencing value exposed to worker code and external effect sinks;
- separation between worker execution state and user-visible verified task state;
- actor/subject delegation and per-user object ownership beneath a tenant;
- integration with LangGraph checkpoints without creating two competing durable
  workflow engines;
- ability to keep MAF as task author and final evaluator.

If Hatchet cannot meet those without a deep fork, the next decision is not simply
"pick another queue." It is between:

1. building the narrow PostgreSQL Task Service already proposed;
2. replacing the proposed control plane and LangGraph runtime with a mature
   durable execution platform such as Temporal;
3. adopting LangGraph Agent Server as the graph-specific task service, accepting
   its license/infrastructure/auth customization requirements;
4. using DBOS as a lighter PostgreSQL-native durable runtime and redesigning
   around its workflow ownership model.

## Evaluation requirements

The target is more than background-job delivery. A viable project must address
or cleanly permit an adapter for:

- durable admission and idempotency;
- canonical task/attempt/command/event/result state;
- independent worker lifecycle;
- worker ownership, heartbeat, reassignment, and stale-write rejection;
- explicit separation of graph checkpoints from task control state;
- task-level and service-level authentication/authorization;
- actor/subject delegation and resource ownership;
- pause, resume, cancellation, typed human input, and evaluation gating;
- versioned workflows and recovery with old code;
- external-effect idempotency or effect-sink fencing;
- Python and local Docker self-hosting;
- integration with LiteLLM and MCP;
- permissive licensing and acceptable operational footprint.

## Comparison summary

| Project | Category | License | Infra | Fit | Main concern |
| --- | --- | --- | --- | --- | --- |
| [Hatchet](https://github.com/hatchet-dev/hatchet) | Task control plane + durable workflows | MIT | PostgreSQL; RabbitMQ optional | **Best first evaluation** | Verify stale completion/effect fencing and user-level delegated ownership |
| [LangGraph Agent Server](https://docs.langchain.com/langsmith/agent-server) | Graph-specific control plane/runtime | Commercial self-hosted runtime requirements | PostgreSQL + Redis + license key | Strong graph fit, weaker platform fit | Licensing, Redis, production path, custom authz, overlaps proposed service |
| [Temporal](https://github.com/temporalio/temporal) | Full durable execution platform | MIT | Temporal services + persistence | Strongest mature replacement | High operational/mental weight; replaces LangGraph durability rather than complementing it |
| [DBOS Transact](https://github.com/dbos-inc/dbos-transact-py) | Embedded PostgreSQL durable runtime/queue | MIT | PostgreSQL | Strong lightweight experiment | Library/runtime rather than complete multi-tenant control plane |
| [Restate](https://github.com/restatedev/restate) | Durable service runtime | BSL 1.1, later Apache 2.0 | Restate server/storage | Technically strong replacement | Not currently OSI open source; different service model |
| [Prefect](https://github.com/PrefectHQ/prefect) | Workflow/data orchestration | Apache 2.0 | Prefect server + DB/workers | Mature but secondary fit | Data-pipeline/deployment abstraction; authz and agent semantics require adaptation |
| [Trigger.dev](https://github.com/triggerdotdev/trigger.dev) | Durable task/agent platform | Apache 2.0 core | Larger self-hosted platform | Strong product, poor runtime match | TypeScript-centric; not a natural independent Python LangGraph worker host |
| [Procrastinate](https://github.com/procrastinate-org/procrastinate) | PostgreSQL Python task queue | MIT | PostgreSQL | Useful queue foundation | No complete control plane/authz/evaluator model; fencing would still be custom |
| [Celery](https://github.com/celery/celery) | Distributed task queue | BSD-3-Clause | Broker + optional result backend | Good optional dispatcher | At-least-once delivery, no object authz/fencing/control-plane semantics |
| [Microsoft Durable Task Python](https://github.com/microsoft/durabletask-python) | Durable orchestration SDK | MIT | Azure Durable Task Scheduler or provider | Worth watching for Microsoft alignment | Current core provider story is not a drop-in local Task Service for this stack |

## 1. Hatchet

### Why it is the closest match

Hatchet describes itself as an orchestration engine for background tasks, AI
agents, and durable workflows. Its open-source control plane includes an API,
engine, PostgreSQL persistence, dashboard, and optional RabbitMQ. Workers are
separate long-running processes and register supported tasks/workflows.

Relevant existing features:

- PostgreSQL durability for task runtime and observability;
- Python SDK and async durable tasks;
- worker slots and worker labels/affinity;
- priorities, retries, backoff, rate limits, concurrency policies, and schedules;
- durable sleeps and event waits;
- cancellation signals;
- worker heartbeat every few seconds and reassignment after missed heartbeats;
- configurable maximum reassignment count, including disabling reassignment for
  unsafe tasks;
- status-based or TTL-based idempotency;
- multi-tenant model, tenant roles, and API-token capabilities;
- separate `worker`, read, run-trigger, cancellation, event, and other token
  capabilities;
- run-bound tokens in current source that constrain workflow spawning and expire
  with the owning run;
- active work on avoiding false reassignment during database outages and graceful
  worker drain.

This is close enough that rebuilding these capabilities without a Hatchet spike
would be premature.

### Where it could replace the proposal

Hatchet could own:

- durable admission and run IDs;
- worker registration and routing;
- queueing, retries, schedules, priorities, and concurrency;
- heartbeat/reassignment;
- run events, logs, status, cancellation, and dashboard;
- tenant-scoped service credentials;
- durable event waits and possibly user-input waits.

MAF could trigger a registered Hatchet workflow and remain the user-facing task
author/evaluator. A Hatchet Python task could invoke a LangGraph graph, with
LangGraph retaining node-level checkpoints.

### Architectural overlap to resolve

Hatchet durable tasks and LangGraph are both durable runtimes. Avoid wrapping an
entire multi-hour LangGraph invocation inside one opaque Hatchet task unless the
Hatchet task can suspend/recover consistently with the LangGraph checkpointer.

Candidate patterns:

1. **Hatchet as control/dispatch only:** one Hatchet task represents a short
   execution attempt that advances LangGraph until completion or interrupt.
2. **Hatchet-native workflow:** replace LangGraph orchestration with Hatchet
   durable tasks and DAGs. This abandons the independent LangGraph requirement.
3. **Nested durable runtime:** long Hatchet durable task hosts LangGraph. Highest
   semantic complexity and least desirable unless officially supported.

Pattern 1 is the closest to the current proposal, but must be proven.

### Gaps requiring a spike

The available documentation/source demonstrates heartbeats, reassignment,
ownership checks, duplicate-assignment handling, capabilities, and idempotency.
It does not by itself prove the exact required fencing contract:

- Is there a monotonically ordered task-attempt epoch available to worker code?
- Does every completion/update reject a worker superseded by reassignment?
- Can that epoch be validated by an external MCP effect gateway?
- Can a checkpoint written by an expired attempt be adopted by a new attempt
  without accepting the old worker's completion?
- Can final execution completion be held pending an external MAF evaluation?

Hatchet's worker token is tenant/capability scoped. The proposed design also
needs actor/subject separation for a service acting on behalf of a chatbot user.
Determine whether run metadata plus custom authorization policy is sufficient,
or whether a thin Task Gateway must enforce user ownership above Hatchet.

### Recommendation

Run a bounded Hatchet Lite/self-hosted spike before writing Task Service code.
Treat success as replacing the control/dispatch schema, not merely adding Hatchet
as another queue beneath it.

## 2. LangGraph Agent Server

### Why it matches

Agent Server already has the architecture proposed for graph execution:

- API servers separate from queue workers;
- PostgreSQL-backed assistants, threads, runs, checkpoints, and long-term store;
- a durable run queue whose worker acquires a lease;
- Redis only for signaling, cancellation, and streaming pub/sub;
- graph checkpoints and status updates;
- streaming, human review, concurrent input, webhooks, MCP, and A2A;
- single-host and split API/queue modes;
- custom authentication and resource/action authorization handlers that can
  attach owner metadata and filter reads.

This is almost exactly a graph-specific Task Service.

### Why it is not the default recommendation

- Standalone self-hosting requires PostgreSQL, Redis, a LangSmith API key, and a
  LangGraph Cloud license key; license verification/usage reporting egress is
  part of the documented setup unless air-gapped arrangements apply.
- Docker/Compose is documented primarily for development/small-scale use;
  Kubernetes is the regularly tested production path.
- standalone auth is off by default;
- LangSmith-key auth validates workspace membership but does not carry role
  detail, so fine-grained policy requires custom auth;
- its resource model is assistants/threads/runs, not the proposed framework-
  neutral task/evaluation model;
- adopting it makes Agent Server the task system rather than an independent OSS
  LangGraph worker behind your own Task Service.

### Recommendation

Evaluate only if the license and infrastructure posture are acceptable and the
goal is to buy a LangGraph-specific runtime. Do not separately build a Task
Service and then place Agent Server behind it without a clear missing boundary.

## 3. Temporal

### Strengths

Temporal is the mature durable-execution benchmark:

- MIT licensed server;
- persisted workflow event history and deterministic replay;
- durable task queues polled only when workers have capacity;
- workflow/activity retries, timeouts, cancellation, signals, queries, and child
  workflows;
- worker versioning and task routing;
- namespaces and mature operational tooling;
- mTLS and pluggable JWT claim mapping/authorization for self-hosted systems.

Temporal can replace nearly all custom Task Service and LangGraph durability.

### Fit problem

Temporal is not a library-sized task queue. It is a service platform with its
own workflow programming model, history service, matching service, persistence,
and operational model. Running LangGraph as one Temporal Activity leaves
LangGraph checkpoints opaque to Temporal and retains nested durability. Mapping
each graph node to an Activity effectively reimplements the graph in Temporal.

Self-hosted security is powerful but opt-in: without configuring an Authorizer,
Temporal's default no-op authorizer allows API requests from reachable clients.

### Recommendation

Choose Temporal only if willing to replace LangGraph as the durable workflow
owner, or if the platform is expected to become multi-host and mission-critical
enough to justify Temporal operations. It is not the smallest way to preserve an
independent LangGraph runtime.

## 4. DBOS Transact

### Strengths

DBOS is a compelling lightweight alternative:

- MIT licensed Python library;
- PostgreSQL-backed workflows, queues, scheduling, notifications, and events;
- workflow IDs and deduplication policies;
- checkpointing at decorated steps and restart recovery;
- queue concurrency and parallel execution;
- owner/executor identity and ownership-conditional recovery in current source;
- authentication roles carried in workflow state, with required-role checks;
- no separate broker/control-plane service required for the open-source library.

Its current code includes ownership tokens (`owner_xid`) that condition outcome
writes and park stale overlapping executions at later writes. This is closer to
fencing than a basic task queue.

### Fit problem

DBOS is primarily an embedded durable runtime. Its hosted/managed Conductor is a
separate control-plane product. The OSS library does not directly provide the
proposed multi-tenant HTTP Task Service, policy model, MAF evaluator lease, event
API, or MCP effect-grant layer.

Like Hatchet, DBOS plus LangGraph creates two durability systems. One must own
workflow replay boundaries.

### Recommendation

Evaluate DBOS if minimal infrastructure and PostgreSQL-only operation outweigh a
ready-made control plane. It is a good source/library foundation, but expect to
build the API and object authorization layer.

## 5. Restate

Restate provides durable service invocations, workflows, timers, promises,
consistent per-entity state, and exactly-once service communication semantics.
It supports Python and has strong technical alignment with resilient agents.

However, current Restate releases use Business Source License 1.1, not an OSI
open-source license. Internal production deployments are permitted by its
additional grant, while offering a public Restate platform service is restricted;
versions convert to Apache 2.0 after their change date.

Adopting Restate would also replace much of the proposed execution and
communication architecture. Evaluate only after legal/license acceptance and if
its service model is preferred over LangGraph checkpoints.

## 6. Prefect

Prefect is mature, Apache 2.0 licensed, Python-native, self-hostable, and has
server-managed flow/task state, workers, work pools, retries, scheduling,
events, concurrency, cancellation, UI, and broad operational experience.

It is optimized around data/workflow deployments rather than interactive agent
task ownership. It can execute LangGraph code, but worker fencing, actor/subject
authz, effect grants, and final MAF evaluation remain application concerns.

Use Prefect when scheduled pipelines, deployment automation, and data operations
are central. It is not the leading fit for this chat-initiated agent runtime.

## 7. Trigger.dev

Trigger.dev's Apache 2.0 core offers long-running tasks, retries, queues,
checkpoint/resume, waits, human input, realtime status, idempotency, versioned
deployments, and agent-oriented observability. It is a strong product-level
alternative.

The core runtime and SDK are TypeScript-oriented. Python can be launched as a
subprocess, but that is not a natural home for an independently managed Python
LangGraph worker. Adopting it would also introduce a broader deployment platform
and likely displace parts of the current Next.js/MAF workflow.

Consider only if moving durable agent execution to TypeScript is acceptable.

## 8. Procrastinate

Procrastinate is a well-maintained MIT-licensed PostgreSQL task queue for Python.
It supports async workers, `SKIP LOCKED` claiming, locks, priorities, retries,
scheduling, cancellation/abort, events, worker heartbeats, and stalled-job
detection.

It is a useful implementation dependency if the decision is still to build the
Task Service. It does not eliminate most design work:

- stalled jobs require explicit retry/recovery policy;
- current claims use worker ID/status rather than the proposed monotonic fencing
  epoch and lease secret;
- object authorization, tenant/user ownership, evaluator gating, operation
  grants, artifacts, and framework-neutral API remain custom;
- it is a task queue, not a LangGraph checkpoint-aware runtime.

Use it only if its schema and lifecycle can be safely extended without fighting
upstream assumptions. A small native Task Service lease implementation may be
clearer than adapting a generic queue.

## 9. Celery

Celery remains an optional dispatcher, as documented in
[the authz/fencing/queue addendum](../../.github/improvements/task-service-authz-fencing-and-queues.md).
It does not replace Task Service state, authorization, fencing, or LangGraph
checkpoints. If eventually needed, prefer RabbitMQ and carry only task references
through Celery messages.

## 10. Microsoft Durable Task Python

Microsoft's MIT-licensed Durable Task Python SDK is relevant because the current
supervisor already uses Microsoft Agent Framework. It provides deterministic,
replay-driven orchestrations, activities, sub-orchestrations, entities, ID reuse,
and workers compatible with Azure Durable Task Scheduler.

It is not currently a drop-in, local, self-hosted Task Service for this stack.
The documented providers center on Azure Durable Task Scheduler and Azure
Functions. Async orchestrators are also currently marked preview. Track it if
Microsoft integration becomes a primary requirement, but do not select it solely
for organizational consistency.

## Build, adopt, or adapt decision

### Adopt Hatchet when all are true

- its control plane can be the canonical task/run system;
- MAF can submit and evaluate without retaining another task lifecycle;
- a LangGraph attempt adapter can stop/recover safely;
- stale assignment completion is rejected or can be hardened without a fork;
- user ownership can be enforced through Hatchet tenancy/capabilities or a thin
  gateway;
- effect-sink grants/fencing can be added outside Hatchet;
- its task/run schema and operational UI are acceptable.

### Adopt LangGraph Agent Server when all are true

- graph-specific assistants/threads/runs are acceptable as the canonical model;
- commercial self-host licensing and required egress are acceptable;
- PostgreSQL + Redis and its tested production deployment model are acceptable;
- custom auth can implement the required user/service boundaries;
- MAF evaluation can be represented without a competing terminal state.

### Adopt Temporal when all are true

- durable workflows are a platform-wide strategic capability;
- the team accepts operating Temporal or using its cloud;
- workflow logic can move to Temporal rather than remain LangGraph-owned;
- namespace-level/custom authz meets ownership needs;
- the migration cost is justified by scale and reliability requirements.

### Adapt DBOS when all are true

- PostgreSQL-only and embedded Python are primary goals;
- building a thin API/authz layer is acceptable;
- DBOS becomes the durable workflow owner, or a very narrow relationship with
  LangGraph is proven;
- its ownership-conditional recovery is validated for the failure matrix.

### Build the proposed Task Service when any are true

- the MAF-author/LangGraph-worker/evaluator split is a hard requirement;
- external-effect fencing epochs/grants are central;
- task state must remain framework-neutral;
- user-level object policy does not map cleanly to candidate resource models;
- candidates require more adaptation than the narrow service itself;
- licensing or infrastructure constraints rule out the closest runtimes.

## Recommended evaluation sequence

### Spike A: Hatchet control plane

Time-box the first investigation around one read-only LangGraph workflow.

Prove:

1. MAF triggers a run with tenant/user metadata and receives a stable run ID.
2. A Python worker advances LangGraph using persistent checkpoints.
3. Kill worker A after checkpoint persistence but before reporting completion.
4. Worker B is assigned and adopts the checkpoint.
5. Worker A wakes and attempts late completion; Hatchet or the adapter rejects it.
6. Cancellation, event wait, and MAF evaluation can remain nonterminal until
   verified.
7. API tokens cannot cross tenant or capability boundaries.
8. Operation grants can fence a mock external effect.

If steps 4-5 cannot be proven without modifying Hatchet internals, record that
as the decisive gap.

### Spike B: DBOS ownership

If Hatchet fails, test DBOS as the minimal PostgreSQL runtime:

1. Map TaskSpec and workflow ID to DBOS workflow state.
2. Validate owner handoff and stale execution parking.
3. Determine whether LangGraph adds value or should be replaced by DBOS steps.
4. Estimate the API/authz/control-plane code still required.

### Paper evaluation: Temporal and Agent Server

Do not deploy these merely for comparison. First decide whether their licensing,
infrastructure, and canonical resource models are acceptable. If yes, evaluate
them as replacements, not dependencies beneath a custom Task Service.

## Evaluation matrix to complete

| Requirement | Hatchet | Agent Server | Temporal | DBOS | Custom Task Service |
| --- | --- | --- | --- | --- | --- |
| Permissive OSS runtime | MIT | No/depends on licensed server | MIT | MIT | Yes |
| PostgreSQL-only initial infra | Yes, Lite mode | No, Redis required | No | Yes | Yes |
| Separate API and workers | Yes | Yes | Yes | Application-defined | Yes |
| Python worker | Yes | Yes | Yes | Yes | Yes |
| Native LangGraph ownership | Adapter required | Yes | No | No | Yes |
| User/service authz | Tenant capabilities; verify user mapping | Custom handlers | Plugins/namespaces | App-defined | Designed explicitly |
| Worker reassignment | Yes | Yes | Yes | Recovery owner | Designed explicitly |
| Exposed fencing epoch for effects | **Must verify** | **Must verify** | Activity semantics; sink still app concern | Owner token; sink still app concern | Explicit requirement |
| Separate checkpoint/task state | Must design adapter | Built around runs + checkpoints | History owns both workflow state | Workflow runtime owns both | Explicit invariant |
| External MAF evaluation gate | Must adapt | Must adapt | Must model | Must build | Explicit |
| MCP effect grants | Custom | Custom | Custom | Custom | Explicit |
| UI/operations included | Yes | Yes | Yes | Conductor separate | Must build minimal UI/runbook |

## Final recommendation

Do not start implementing the custom Task Service until completing a Hatchet
spike focused narrowly on stale-worker fencing and LangGraph checkpoint adoption.
Hatchet is sufficiently aligned that it may remove months of control-plane work.

Keep the custom proposal as the acceptance contract. If Hatchet cannot satisfy
that contract, its failure will identify exactly which custom features are truly
necessary. Avoid selecting a project based only on a feature checklist; worker
reassignment without stale completion/effect fencing is the central proof.

## References

- [Hatchet repository](https://github.com/hatchet-dev/hatchet)
- [Hatchet documentation](https://docs.hatchet.run/home)
- [Hatchet self-hosting](https://docs.hatchet.run/self-hosting)
- [Hatchet API token capabilities](https://docs.hatchet.run/home/api-tokens)
- [Temporal repository](https://github.com/temporalio/temporal)
- [Temporal Task Queues](https://docs.temporal.io/task-queue)
- [Temporal self-hosted security](https://docs.temporal.io/self-hosted-guide/security)
- [DBOS Transact Python](https://github.com/dbos-inc/dbos-transact-py)
- [LangGraph Agent Server](https://docs.langchain.com/langsmith/agent-server)
- [LangGraph standalone server](https://docs.langchain.com/langsmith/deploy-standalone-server)
- [LangGraph auth](https://docs.langchain.com/langsmith/auth)
- [Restate repository](https://github.com/restatedev/restate)
- [Prefect repository](https://github.com/PrefectHQ/prefect)
- [Trigger.dev repository](https://github.com/triggerdotdev/trigger.dev)
- [Procrastinate repository](https://github.com/procrastinate-org/procrastinate)
- [Microsoft Durable Task Python](https://github.com/microsoft/durabletask-python)
- [Task Service proposal](../../.github/improvements/task-service-langgraph-runtime.md)
- [Task Service authz/fencing addendum](../../.github/improvements/task-service-authz-fencing-and-queues.md)