# Architecture Improvement Proposals

Documents in this directory are proposals or historical plans. They do not
describe deployed behavior unless current source and manifests independently
confirm it.

Completed decision records belong in [`docs/decisions`](../../docs/decisions).
Task execution evidence belongs in [`docs/task-logs`](../../docs/task-logs) so
this directory remains an active backlog and reference for unresolved work.

Proposals are evaluated against one product intent: Core Services should provide
long-running chat sessions that can implement, validate, checkpoint, and resume
real project work. A redesign is useful only if it strengthens that contract,
its authorization and recovery boundaries, or observable completion evidence.

Use [the architecture baseline](../architecture-summary.md) for current-state
orientation and verify material claims against implementation. Where this index
and the baseline disagree, the baseline is the more reliable document.

Statuses below were last verified against source on 2026-12-12.

| Document | Status | Purpose |
| --- | --- | --- |
| [Architecture improvement assessment](architecture-improvement-assessment-2026-12-29.md) | **Implemented in part — hardening plan adopted** | Evidence-grounded assessment, scorecard, prioritized options, implemented improvements, and remaining acceptance gates |
| [Hatchet adoption plan](hatchet-adoption-plan.md) | **Partial — operator cutover** | Hatchet, LangGraph, Gateway, authorization, idempotency, mapping, projection, stack lifecycle, and a nine-boundary failure matrix exist. The document's own claim that the worker executes only `normalize_v1` is stale; see the corrections below |
| [Hatchet implementation roadmap](hatchet-implementation-roadmap.md) | **Partial — operator cutover** | Control plane, Gateway, worker, checkpointing, chatbot/MAF adapter, and stack lifecycle are live. Its host/browser-workflow gap is stale; see the corrections below |
| [Task Service with independent LangGraph runtime](task-service-langgraph-runtime.md) | **Superseded — reference** | Retains the custom control-plane acceptance contract if Hatchet fails a required gate |
| [Task Service authz, fencing, and queue options](task-service-authz-fencing-and-queues.md) | **Reference — partial proof** | Gateway object authorization is implemented. Mutating-effect fencing remains unproven, and the reassignment harness observes stale-worker behavior rather than fencing it |
| [LangChain as an Agent Framework subtool](langchain-agent-framework-subtool.md) | **Superseded — rejected** | Historical nested-child design; must not be deployed alongside the selected Hatchet direction |
| [LangChain subtool proof-of-concept checklist](langchain-subtool-poc-checklist.md) | **Superseded — historical gate** | Checklist is retained for decision history; unchecked items are not an active backlog |
| [Original redesign](redesign.md) | **Partial — major components implemented** | Session API/client, staged pipeline, context management, memory service, and host-policy loading exist; phase-level completion and acceptance verification remain |

## Corrections to earlier versions of this index

Two claims in previous revisions no longer match the code.

The MAF adapter is no longer limited to the constrained `normalize_v1` POC. It
submits `agent_v1` and `langgraph_v1` from `platform_tasks.py`. `normalize_v1`
survives only as the default discriminator value in `task_platform/contracts.py`
and as the smoke and failure-injection path.

The host/browser Agent Framework workflow is no longer missing from the durable
path. `AgentFrameworkClient` in `task_platform/engines/agent_framework.py`
submits the full MAF `/tasks` contract, polls to a terminal state, and
propagates cancellation.

## Current implementation state

Verified source evidence includes:

- the original Agent Framework redesign's separate session store, three-stage
  planner/generator/evaluator pipeline, context manager, and pgvector-backed
  memory service;
- Ubuntu MCP policy-file loading and a read-only effective-policy endpoint;
- isolated Hatchet Lite control, PostgreSQL queue/history, a scoped-token Task
  Gateway, durable idempotent admission under PostgreSQL advisory locks, a
  dedicated checkpoint database, status/event/trace projection, cancellation
  auditing, and recovery scripts;
- a worker that dispatches three contract discriminators: `agent_v1` to the
  host/browser-capable MAF runner, `normalize_v1` to the direct and LangGraph
  smoke path, and `langgraph_v1` to an allowlisted graph registry containing
  `normalize_text` and `retrieval_answer`;
- root-stack lifecycle management for Hatchet and Task Platform;
- a chatbot route that sends configured platform-operator user IDs to the
  Gateway.

A naming caveat worth carrying into further work: `agent_v1`, `normalize_v1`,
and `langgraph_v1` are discriminators on `SmokeTaskInput`, not separately
registered Hatchet workflows. The worker registers exactly two Hatchet tasks,
`core-services-smoke-v1` and `core-services-reassignment-probe-v1`.

Not yet complete:

- cutover scope beyond configured operators; non-operator traffic still takes
  the legacy direct path;
- capability-aware routing. Operator routing is a user-ID membership test, not
  an inspection of what a request needs. This no longer costs capability, since
  the single destination is host/browser-capable, so it is now a routing-design
  item rather than a correctness gap;
- user-level identity binding. The Gateway authenticates one shared service
  token and then trusts `X-Actor-ID` and `X-Subject-ID` verbatim. Stored-subject
  comparison prevents cross-subject reads but not subject assertion at
  admission;
- stale-worker and external-effect fencing. `scripts/reassignment-proof.sh`
  demonstrates that Hatchet's authoritative result stays bound to the recovering
  worker, and deliberately asserts that the stale worker still runs to
  completion. No lease, epoch, or fencing token exists in the worker path;
- canary deployment, promotion gates, operational SLOs, and rollback rehearsal.

Claims about runtime evidence have been removed from this index. Execution
results belong in `task-platform/evidence/`, which is regenerated per run,
rather than in a document that is not re-validated when the system changes.

## Proposal lifecycle

1. Record the problem and measurable requirements.
2. Compare against the current architecture and a minimal-change option.
3. Define contracts, trust boundaries, failure semantics, migration, rollback,
   and acceptance criteria.
4. Run a bounded proof of concept without changing public contracts.
5. Record evidence and an explicit adopt, revise, defer, or reject decision.
6. If adopted, move operational truth into service and cross-cutting docs; keep
   this proposal as decision history.

## Keeping this index honest

This index drifts because it restates implementation detail that lives
elsewhere. When a proposal's status changes, prefer linking to the baseline or
the owning service README over copying claims here, and record the verification
date whenever a status is reaffirmed.