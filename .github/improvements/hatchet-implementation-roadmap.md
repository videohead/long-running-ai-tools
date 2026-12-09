# Hatchet Implementation Roadmap

Status: **Partial — managed operator cutover and MAF adapter implemented; full
capability, later gates, canary, and broad cutover pending**

Decision basis: [Hatchet Adoption Plan](hatchet-adoption-plan.md)

Estimate date: 2026-12-08

## Current implementation evidence

The isolated Docker spike now includes:

- authenticated Hatchet Lite `v0.123.4` with PostgreSQL queue and persisted run
  history;
- capability-scoped worker and run trigger/read/manage tokens;
- a non-root Python worker with Hatchet SDK `2.0.3` and LangGraph `1.3.0`;
- interchangeable direct and LangGraph engines behind a typed contract;
- a dedicated PostgreSQL LangGraph checkpointer with strict MessagePack mode;
- correlated Hatchet workflow/task/worker/attempt identities;
- ordered execution stage timelines with durations;
- structured start/completion/failure logs;
- normalized failure category, code, retryability, and outcome ambiguity;
- authenticated Task Gateway with durable platform IDs and ownership metadata;
- PostgreSQL advisory-lock admission and subject-scoped idempotency;
- indistinguishable cross-subject/missing-task responses and audited cancellation;
- joined Gateway/Hatchet trace projection and a repeatable nine-boundary matrix;
- two-phase admission journal with post-admission mapping recovery;
- successful direct and LangGraph tasks plus a classified failed Hatchet run;
- Hatchet history and LangGraph checkpoint persistence across isolated restart;
- verified non-recreation of the existing Agent Framework container.

The root stack script now manages Hatchet and Task Platform lifecycle. A bounded
MAF `/platform/tasks` adapter is enabled for configured platform-operator users
and has processed live Gateway tasks, but the worker remains limited to
`normalize_v1`. Capability-aware host/browser migration, user interrupts,
reassignment/stale-worker proof, canary, and broad production cutover remain
pending.

Latest evidence: `task-platform/evidence/failure-matrix-1796779013.json` records
all nine boundary cases passing in one uninterrupted run. Runtime evidence is
ignored by source-control rules; rerun the harness when images, SDKs, or boundary
contracts change.

## Capable timeline

Expected elapsed time:

| Staffing | Read-only production cutover | First guarded mutation workflow |
| --- | --- | --- |
| One senior engineer | 10–14 weeks | 13–19 weeks |
| Two engineers with clear ownership | 7–9 weeks | 10–13 weeks |
| Three engineers | 6–8 weeks | 9–12 weeks |

Adding more than three engineers is unlikely to shorten the first six weeks.
The critical path is semantic proof, not code volume: Hatchet reassignment,
LangGraph checkpoint adoption, user ownership, and MAF evaluation must behave
correctly under injected failures.

The estimates assume:

- the existing services remain operational during migration;
- the first workflow is read-only architecture/web research;
- Hatchet Lite is used for the proof of concept;
- PostgreSQL remains the initial Hatchet message queue;
- no public Hatchet route is added;
- no new identity provider is introduced in the first release;
- LangGraph is retained only if the comparison proves value;
- infrastructure is one Docker host.

RabbitMQ, multi-host workers, public dashboard access, SSO, or host mutation add
scope and should not be placed on the initial critical path.

## Delivery principles

1. Preserve current production behavior until canary gates pass.
2. Put platform contracts in framework-neutral packages and schemas.
3. Keep Hatchet SDK types inside the Hatchet adapter and worker packages.
4. Keep LangGraph types inside the graph runtime package.
5. Keep user identity and object authorization in Task Gateway.
6. Use separate Compose projects and independently versioned images.
7. Treat every phase as deployable, observable, and reversible.
8. Extract control from MAF only after Hatchet proves the required semantics.
9. Do not combine durable ownership systems for the same task.
10. Promote by evidence and failure tests, not by happy-path demos.

## Target Docker projects

```mermaid
flowchart TB
    subgraph Existing[Existing projects]
        Chat[chatbot]
        MAF[agent-framework-service]
        LL[litellm]
        MCP[ubuntu-mcp + browser-mcp]
        AgentDB[(agent-vector-db)]
    end

    subgraph HatchetProject[hatchet-control project]
        Hatchet[hatchet-lite or engine/dashboard]
        HatchetDB[(hatchet-postgres)]
    end

    subgraph TaskPlatform[task-platform project]
        Gateway[task-gateway]
        Worker[hatchet-langgraph-worker]
        Evaluator[hatchet-maf-evaluator]
        Migrations[task-platform-migrate]
    end

    Chat --> MAF
    MAF --> Gateway
    Gateway --> Hatchet
    Hatchet --> Worker
    Hatchet --> Evaluator
    Worker --> LL
    Worker --> MCP
    Worker --> AgentDB
    Evaluator --> MAF
```

Keep `hatchet-control` and `task-platform` separate:

- Hatchet can be upgraded, backed up, or replaced independently.
- Platform adapters can deploy without recreating the Hatchet database.
- The same worker image can be canaried against a test Hatchet tenant.
- Gateway rollback does not tear down active Hatchet runs.

Do not add either project to `/opt/core-services/scripts/stack` until the end of
the isolated proof-of-concept phase. Initially provide project-local lifecycle
commands and health checks.

## Repository layout

Recommended additions:

```text
core-services/
  task-platform/
    AGENTS.md
    README.md
    compose.yaml
    .env.example
    contracts/
      task-spec.schema.json
      task-status.schema.json
      task-event.schema.json
      task-command.schema.json
      execution-result.schema.json
      evaluation-result.schema.json
    task_gateway/
      api/
      authn/
      authz/
      domain/
      adapters/
        hatchet/
        legacy_maf/
      persistence/
    worker/
      workflows/
      execution/
      adapters/
        langgraph/
        litellm/
        mcp/
      evidence/
    evaluator/
      maf_client/
      policies/
    tests/
      contract/
      integration/
      failure_injection/
      e2e/
  hatchet-control/
    README.md
    compose.yaml
    compose.production.yaml
    migrations/
    operations/
```

Do not place the new runtime inside `agent-framework-service`. Shared source code
between images should be a small package with explicit versioning, not a relative
import across service directories.

## Abstraction boundaries

### Framework-neutral domain package

Define stable domain models:

- `TaskSpec`
- `PlatformTaskId`
- `TaskStatus`
- `TaskEvent`
- `TaskCommand`
- `ExecutionResult`
- `EvaluationResult`
- `InterruptRequest`
- `EvidenceReference`
- `BudgetUsage`

These models contain JSON-compatible primitives only. They must not import
Hatchet, LangGraph, MAF, FastAPI, or database classes.

### Task backend port

Gateway business logic depends on an interface such as:

```python
class TaskBackend(Protocol):
    async def submit(self, spec: TaskSpec, identity: IdentityContext) -> TaskRef: ...
    async def get(self, task_id: PlatformTaskId, identity: IdentityContext) -> TaskView: ...
    async def events(self, task_id: PlatformTaskId, after: str | None, identity: IdentityContext) -> EventPage: ...
    async def command(self, task_id: PlatformTaskId, command: TaskCommand, identity: IdentityContext) -> CommandReceipt: ...
```

Implementations:

- `HatchetTaskBackend`
- temporary `LegacyMafTaskBackend`
- in-memory fake for contract tests

Only `HatchetTaskBackend` knows Hatchet run/workflow APIs.

### Execution engine port

Hatchet task functions call an engine interface:

```python
class ExecutionEngine(Protocol):
    async def advance(self, request: ExecutionRequest) -> ExecutionYield: ...
```

Implementations:

- `LangGraphExecutionEngine`
- simple deterministic fake
- optional direct Hatchet-native engine for comparison

An `ExecutionYield` is `completed`, `waiting_input`, `yielded`, or `failed`, with
a bounded checkpoint reference and evidence envelope.

### Model and tool ports

- `ModelGateway`: LiteLLM-specific implementation hidden behind a typed call API.
- `ToolGateway`: MCP adapter with server-side workflow tool profiles.
- `MemoryGateway`: existing memory service adapter.
- `Evaluator`: MAF evaluation adapter.

This permits replacing LiteLLM, MCP client library, memory service, or evaluator
without changing graph and workflow contracts.

### Identity and policy ports

- `IdentityVerifier`: verifies service credential and signed user delegation.
- `TaskAuthorizer`: actor + subject + action + resource decision.
- `OperationGrantIssuer`: added only before mutation workflows.
- `AuditSink`: records bounded allow/deny and lifecycle decisions.

## Docker baseline

### Hatchet control project

Proof-of-concept services:

- `hatchet-postgres`
- `hatchet-lite`

Requirements:

- pinned image digest;
- loopback-only dashboard/API and gRPC binds;
- named data/config volumes;
- generated non-default database credentials from secret files;
- authentication enabled;
- no auto-email verification;
- no dev image or fixed dev token;
- health checks for PostgreSQL, HTTP API, and gRPC readiness;
- local logging rotation;
- backup/restore scripts outside the container image;
- migration step runs before engine start;
- `read_only`/`no-new-privileges` wherever Hatchet supports it;
- resource limits documented and tested.

Use a dedicated database in the existing agent PostgreSQL instance only if
Hatchet supports the target PostgreSQL version and backup/restore isolation is
acceptable. A separate Hatchet PostgreSQL container is operationally clearer for
the spike and avoids migration privileges against `agent-vector-db`.

### Task platform project

Services:

- `task-gateway`: FastAPI, loopback-only internal API.
- `hatchet-langgraph-worker`: Python worker, no inbound port.
- `hatchet-maf-evaluator`: Python worker, no inbound port.
- `task-platform-migrate`: one-shot mapping/audit schema migration.

Security posture:

- non-root users;
- read-only roots;
- writable tmpfs only where required;
- no Docker socket;
- no host root mount;
- secrets mounted as files;
- worker receives only worker token, LiteLLM client key, selected MCP key, and
  graph-checkpoint database credential;
- evaluator receives only evaluator Hatchet token and MAF service credential;
- gateway receives trigger/read/cancel Hatchet token, identity verification key,
  and mapping database credential.

## Timeline by phase

## Phase 0: requirements and baseline

**One engineer:** Week 1  
**Two engineers:** 3–5 working days

Deliverables:

- freeze current chatbot-to-MAF task schemas as JSON fixtures;
- contract tests for submit, duplicate submission, poll, cancel, failure,
  timeout, and terminal evaluation;
- 10–20 read-only research tasks with expected evidence characteristics;
- baseline current MAF quality, duration, model calls, tool calls, and failures;
- exact Hatchet image/SDK versions selected and pinned;
- architecture decision and risk register reviewed.

Gate:

- no implementation begins until task semantics and comparison corpus are
  executable tests.

## Phase 1: isolated Hatchet Docker foundation

**One engineer:** Weeks 2–3  
**Two engineers:** Week 2

Deliverables:

- `/opt/core-services/hatchet-control/compose.yaml`;
- authenticated Hatchet Lite with PostgreSQL queue;
- pinned image digests and verified signatures/SBOM;
- secret initialization process;
- least-privilege Gateway and worker tokens;
- health/readiness checks;
- backup, restore, upgrade, and teardown runbooks;
- local dashboard reachable only over loopback or SSH forwarding;
- smoke workflow from a disposable Python worker.

Gate:

- restart Hatchet and PostgreSQL without losing admitted/completed smoke runs;
- restore database into a clean Compose project and inspect the same run;
- unauthorized token/capability tests fail correctly.

Do not add Hatchet to the main stack script yet.

## Phase 2: contracts and Task Gateway skeleton

**One engineer:** Weeks 3–4  
**Two engineers:** Weeks 2–3, parallel with late Phase 1

Deliverables:

- framework-neutral contract package and JSON schemas;
- Task Gateway API with fake backend;
- identity context with actor/subject separation;
- deny-by-default ownership policy;
- platform task ID to Hatchet run ID mapping schema;
- Hatchet backend adapter for trigger, status, events, and cancel;
- temporary legacy MAF backend adapter;
- idempotent submit contract;
- OpenAPI and contract test suite.

Gate:

- the same contract tests pass against fake and legacy MAF adapters;
- Hatchet adapter passes admission/status/cancel tests without leaking Hatchet
  types into gateway domain code;
- user A cannot discover or control user B's mapped task.

## Phase 3: read-only Hatchet worker

**One engineer:** Weeks 5–6  
**Two engineers:** Weeks 3–4

Deliverables:

- pinned Python worker image;
- one typed `research_v1` workflow;
- LiteLLM model adapter;
- Browser MCP and safe Ubuntu read-tool adapters;
- bounded evidence/result schema;
- budgets for wall time, model calls, tool calls, tokens, and artifacts;
- run ID/OpenTelemetry propagation;
- deterministic fake model/tools for tests;
- direct Hatchet-native implementation of the simplest workflow for comparison.

Gate:

- worker completes representative tasks using local LiteLLM models;
- selected MCP tools work with auth and bounded outputs;
- no credentials appear in Hatchet input/output, logs, or artifacts;
- cancellation and retries remain truthful;
- direct Hatchet-native versus LangGraph comparison establishes whether
  LangGraph adds value.

## Phase 4: LangGraph checkpoint and reassignment proof

**One engineer:** Weeks 7–8  
**Two engineers:** Weeks 5–6

This is the hardest gate and may extend the schedule.

Deliverables:

- persistent LangGraph PostgreSQL checkpointer in a separate schema/role;
- bounded graph-advance adapter;
- checkpoint metadata linked to Hatchet run/task IDs;
- failure-injection harness that pauses or kills worker processes at defined
  boundaries;
- reassignment and late-result tests;
- documented Hatchet assignment identity/fence behavior;
- minimal gateway fencing shim only if required.

Failure matrix:

- before graph checkpoint;
- after graph checkpoint, before Hatchet child result;
- during LiteLLM call;
- during Browser MCP call;
- worker disconnect and reassignment;
- original worker resumes after reassignment;
- Hatchet/database outage during heartbeat;
- workflow code version mismatch.

Gate:

- a new assignment recovers compatible checkpoint progress;
- stale worker cannot overwrite a newer attempt result;
- Hatchet and Gateway status never infer completion from checkpoint existence;
- ambiguous outcomes are surfaced, not blindly retried.

If this gate fails, choose one:

- remove LangGraph and use Hatchet-native durable tasks;
- add the narrow execution-fence shim;
- stop adoption if neither can meet correctness requirements.

## Phase 5: MAF author and evaluator integration

**One engineer:** Weeks 8–9  
**Two engineers:** Week 6

Deliverables:

- MAF-to-Gateway typed client;
- TaskSpec creation/validation from MAF plans;
- dedicated Hatchet MAF evaluator task;
- PASS/PARTIAL/FAIL mapping;
- evaluator retries and outage behavior;
- Gateway status projection that distinguishes executing, waiting input,
  evaluating, verified success, and verified failure;
- feature flag selecting legacy or Hatchet backend.

Gate:

- execution output cannot become user-visible success before evaluation;
- MAF restart after admission does not lose task identity;
- evaluator outage leaves task pending evaluation;
- legacy synchronous MAF chat remains unchanged.

## Phase 6: durable user interaction

**One engineer:** Weeks 9–10  
**Two engineers:** Weeks 6–7

Deliverables:

- typed interrupt contract;
- Hatchet durable event wait with scoped key/expression and lookback;
- Gateway resume/input endpoint;
- duplicate and wrong-user event rejection;
- chatbot progress and input UI compatibility;
- eviction versus cancellation handling;
- restart tests while waiting.

Gate:

- user input survives worker, MAF, Hatchet, and chatbot reconnects;
- an answer can satisfy only its exact user/task/interrupt;
- waiting tasks consume no active worker slot;
- cancellation cannot be mistaken for eviction.

## Phase 7: shadow and canary

**One engineer:** Weeks 10–12  
**Two engineers:** Weeks 7–8

Deliverables:

- shadow submission or offline matched-corpus comparison;
- explicit canary workflow/feature flag;
- dashboards for success, latency, retries, reassignment, evaluation, token use,
  queue delay, and checkpoint storage;
- alerting and incident runbook;
- rollback rehearsal;
- production choice between Hatchet Lite and full engine deployment.

Canary progression:

1. operator-only tasks;
2. one named test user;
3. explicit `research_v1` requests;
4. 10% of eligible read-only tasks;
5. 50%;
6. all eligible read-only tasks.

Gate:

- no critical/high security or recovery defects;
- quality does not regress against baseline;
- queue and execution latency meet agreed SLO;
- rollback works without moving active runs;
- backup/restore and version rollback are rehearsed.

## Phase 8: read-only production cutover

**One engineer:** Weeks 12–14  
**Two engineers:** Weeks 8–9

Deliverables:

- Hatchet/Gateway becomes canonical for eligible new long-running tasks;
- chatbot polls Gateway by platform task ID;
- existing MAF tasks drain in place;
- main stack script gains Hatchet and Task Platform only after ownership and
  startup order are documented;
- service docs and architecture baseline updated from proposal to operational
  truth;
- legacy MAF task admission disabled behind rollback flag, not immediately
  deleted.

Suggested startup order:

1. Hatchet PostgreSQL
2. Hatchet migration/config initialization
3. Hatchet control plane
4. existing LiteLLM, MCP, agent DB/session/memory dependencies as appropriate
5. Task Gateway
6. Hatchet execution worker
7. Hatchet evaluator worker
8. Agent Framework
9. chatbot

Gate:

- seven days of stable read-only operation or an agreed run count;
- no active legacy MAF task before retiring old task endpoints;
- operator can identify any task across chatbot, MAF, Gateway, Hatchet,
  LangGraph checkpoint, LiteLLM, and MCP logs.

## Phase 9: guarded mutation

**Additional one engineer:** 3–5 weeks  
**Additional two engineers:** 2–4 weeks

Do not combine this with read-only cutover.

Deliverables:

- operation grant issuer in Gateway;
- effect epoch/fence tied to current Hatchet attempt or shim ownership;
- MCP policy gateway verifies grant, tool, resource, digest, expiry, and nonce;
- operation ledger and ambiguous outcome state;
- one idempotent mutation workflow;
- user approval and policy re-check after waits;
- host-effect recovery and reconciliation runbooks.

Gate:

- stale worker's effect is rejected at the sink;
- duplicate grant cannot commit twice;
- database/control-plane outage fails closed before mutation;
- crash after effect but before report becomes explicit `unknown`/review state;
- no broad host mutation is enabled without per-operation evidence.

## Parallel workstreams for two engineers

### Engineer A: control plane and platform integration

- Hatchet Docker deployment and operations;
- Task Gateway contracts, identity, policy, mapping, and Hatchet adapter;
- MAF and chatbot integration;
- evaluator and canary controls.

### Engineer B: execution runtime and verification

- worker image and workflow;
- LiteLLM/MCP adapters;
- LangGraph checkpointer and advancement;
- failure injection, reassignment/fencing proof, evidence model;
- performance and recovery tests.

Shared reviews are mandatory at:

- contract freeze;
- Hatchet token/capability model;
- checkpoint/task-state boundary;
- stale-worker gate;
- user-input gate;
- production cutover.

## CI and test lanes

### Fast lane

- schema validation;
- domain and policy unit tests;
- adapter contract tests with fakes;
- deterministic workflow tests;
- lint/type checks;
- dependency and image-policy checks.

### Service lane

- Hatchet Lite + PostgreSQL test stack;
- real Task Gateway/Hatchet SDK tests;
- worker registration and run lifecycle;
- real LiteLLM synthetic model probes;
- in-process fake MCP or test MCP peers.

### Failure lane

- Docker kill/restart at named checkpoints;
- network partition simulation;
- stale worker and late completion;
- database outage;
- evaluator outage;
- cancellation/eviction/input races;
- backup/restore.

### Nightly comparison lane

- matched task corpus against legacy MAF and Hatchet;
- quality/evidence evaluation;
- token/model/tool call counts;
- latency and storage growth;
- concurrency and leak tests.

## Versioning policy

Version independently:

- platform TaskSpec schema;
- Gateway API;
- Hatchet workflow name/version;
- worker image digest;
- LangGraph graph/checkpoint schema;
- evidence/result schema;
- MAF evaluation policy;
- tool policy profile.

Every admitted run records all versions. A worker must not resume a checkpoint
with incompatible code. Keep old worker images available until their runs drain
or a tested checkpoint migration exists.

## SLOs to define before canary

At minimum:

- admission availability and latency;
- queued-to-start latency;
- progress event freshness;
- read-only task completion rate;
- evaluator completion rate;
- recovery time after worker loss;
- duplicate/ambiguous outcome rate;
- cancellation acknowledgement time;
- checkpoint and Hatchet DB growth;
- maximum concurrent model/tool calls;
- restore point and restore time objectives.

## Schedule risks

Highest-risk items:

1. Hatchet stale completion semantics do not expose enough assignment identity.
2. Nested Hatchet/LangGraph durability proves unnecessarily complex.
3. Local model structured output/tool behavior is weaker in the new worker.
4. Browser MCP shared-state isolation limits worker concurrency.
5. MAF evaluation as a Hatchet task introduces circular availability coupling.
6. Hatchet Lite is insufficient for production and full deployment adds
   operations work.
7. Existing chatbot polling holds a request too long and needs a durable UI
   revisit.

Schedule handling:

- add 1–2 weeks if a fencing shim is needed;
- subtract 1–2 weeks if Hatchet-native durable tasks replace LangGraph;
- add 1 week if full Hatchet Compose is required before canary;
- add 2–4 weeks for RabbitMQ/HA/SSO/multi-host production requirements;
- add 3–5 weeks for the first mutation workflow.

## Definition of done for read-only cutover

- Hatchet selected version and images are pinned and verified.
- All six adoption proof gates pass.
- Gateway API and user ownership policy pass contract/security tests.
- Worker recovery and stale completion tests pass.
- MAF evaluation gates every reported completion.
- User interrupt survives restarts.
- Backup, restore, upgrade, rollback, and secret rotation are rehearsed.
- Canary metrics meet SLOs.
- Legacy path remains a tested rollback option.
- Operational docs replace planning assumptions.
- No runtime service relies on `.github/improvements` as configuration.