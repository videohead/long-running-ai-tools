# Architecture Improvement Proposals

Documents in this directory are proposals or historical plans. They do not
describe deployed behavior unless current source and manifests independently
confirm it.

Use [the architecture baseline](../architecture-summary.md) for current-state
orientation and verify material claims against implementation.

| Document | Status | Purpose |
| --- | --- | --- |
| [Hatchet adoption plan](hatchet-adoption-plan.md) | **Partial — operator cutover** | Hatchet, LangGraph, Gateway, authorization, idempotency, mapping, projection, stack lifecycle, and a nine-boundary failure matrix exist; a configured operator is routed to a constrained workflow, while general host/browser work and stale-worker gates remain |
| [Hatchet implementation roadmap](hatchet-implementation-roadmap.md) | **Partial — operator cutover** | Control plane, Gateway, worker, checkpointing, chatbot/MAF adapter, and stack lifecycle are live; full-capability migration, canary, recovery gates, and broad cutover remain |
| [Existing Task Service projects](existing-task-service-projects.md) | **Completed — decision** | Hatchet was selected over the compared alternatives for the POC; this status records the decision, not production adoption |
| [Task Service with independent LangGraph runtime](task-service-langgraph-runtime.md) | **Superseded — reference** | Retains the custom control-plane acceptance contract if Hatchet fails a required gate |
| [Task Service authz, fencing, and queue options](task-service-authz-fencing-and-queues.md) | **Reference — partial proof** | Gateway authorization is implemented, but mutating-effect fencing and stale-worker rejection remain to be proven |
| [LangChain as an Agent Framework subtool](langchain-agent-framework-subtool.md) | **Superseded — rejected** | Historical nested-child design; must not be deployed alongside the selected Hatchet direction |
| [LangChain subtool proof-of-concept checklist](langchain-subtool-poc-checklist.md) | **Superseded — historical gate** | Checklist is retained for decision history; unchecked items are not an active backlog |
| [Original redesign](redesign.md) | **Partial — major components implemented** | Session API/client, staged pipeline, context management, memory service, and host-policy loading exist; phase-level completion and acceptance verification remain |

## Completed implementation summary

Verified source evidence now includes:

- the original Agent Framework redesign's separate session store, three-stage
  planner/generator/evaluator pipeline, context manager, and pgvector-backed
  memory service;
- Ubuntu MCP policy-file loading and a read-only effective-policy endpoint;
- isolated Hatchet Lite control, PostgreSQL queue/history, a scoped-token Task
  Gateway, durable idempotent admission, direct and LangGraph workers, a
  dedicated checkpoint database, status/event/trace projection, cancellation
  auditing, and recovery scripts;
- an Agent Framework `platform/tasks` adapter that can submit and poll the
  constrained `normalize_v1` POC workflow.
- root-stack lifecycle management for Hatchet and Task Platform;
- a live chatbot route for configured platform-operator user IDs. Runtime
  evidence confirms this route persisted and evaluated Gateway tasks.

Not yet complete:

- a full-capability chatbot/MAF-to-Hatchet cutover;
- capability-aware routing so platform-operator host/browser requests do not
  enter the normalization-only workflow;
- the existing host/browser Agent Framework workflow on Hatchet;
- user-level identity binding for caller-supplied subjects;
- stale-worker and external-effect fencing;
- canary deployment, promotion gates, operational SLOs, and rollback rehearsal.

## Proposal lifecycle

1. Record the problem and measurable requirements.
2. Compare against the current architecture and a minimal-change option.
3. Define contracts, trust boundaries, failure semantics, migration, rollback,
   and acceptance criteria.
4. Run a bounded proof of concept without changing public contracts.
5. Record evidence and an explicit adopt, revise, defer, or reject decision.
6. If adopted, move operational truth into service and cross-cutting docs; keep
   this proposal as decision history.