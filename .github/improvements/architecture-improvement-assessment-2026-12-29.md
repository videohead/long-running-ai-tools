# Core Services Architecture Improvement Assessment

Status: **Current-state hardening adopted; tool/MCP contract gaps remain**

This assessment reviews the repository, implementation documentation, proposal
history, recent task-related commits, and available task evidence. It separates
checked-in intent from runtime observation. The live stack was not changed
during review.

## 1. Executive verdict

Core Services has the right product shape for durable project work: a chat
identity, a staged Agent Framework pipeline, checkpointed session state, a
privileged but separate host-tool service, and an operator-gated Hatchet path.
Its largest general risk is not service count; it is the gap between durable
state and safe replay of external side effects.

The tool-calling layer now needs a focused hardening pass. Reviewed failures
include a missing dependency, a 300-second preflight pause, and browser
research exhausting its call/time budget without evidence. More importantly,
Ubuntu MCP returns structured, retry-classified errors while Browser MCP
converts most exceptions to ordinary text that the runner may treat as a
successful tool result. The harness also admits tasks without verifying all
required MCP capabilities, and Browser MCP shares one global browser context.
Priority recommendations are a versioned `ToolResult` contract, per-server
required-tool preflight, task-scoped browser state, end-to-end MCP transport
tests, and `run_id` correlation inside both MCP services. Keep the current
topology and harden these boundaries rather than adding a new broker. Redesign
is justified only by explicit multi-host, multi-tenant, or exactly-once
requirements.

## 2. Architecture model

Core Services is a single-host Docker platform composed of independently
operated Compose projects. Chatbot, external Edge, and model clients converge on
LiteLLM for inference. Agent Framework owns planning, tool-enabled generation,
evaluation, sessions, and semantic memory. Hatchet and Task Gateway provide the
selected operator's durable execution supervisor. Ubuntu MCP and Browser MCP are
the mutation boundaries.

```mermaid
flowchart LR
    U[User or client] --> P[Traefik / authenticated frontend]
    P --> C[Chatbot and auth]
    P --> E[Agent API Edge]
    C --> L[LiteLLM]
    E --> L
    C --> A[Agent Framework]
    E --> A
    A --> PL[Tool-free planner]
    PL --> G[Tool-enabled generator]
    G --> EV[Tool-free evaluator]
    G --> M[Ubuntu MCP]
    G --> B[Browser MCP]
    M --> H[Host files and Docker socket]
    A --> S[Session API]
    A --> MEM[Memory API]
    S --> V[(pgvector)]
    MEM --> V
    A -. operator path .-> GW[Task Gateway]
    GW --> HC[Hatchet control plane]
    HC --> W[Task Platform worker]
    W --> A
    W --> CK[(Checkpoint database)]
```

Ordinary chat delegates model inference to LiteLLM. Durable work is created by
the chatbot or Edge and owned by Agent Framework or, for configured platform
operators, by Gateway/Hatchet. The planner and evaluator cannot mutate external
state; the generator is the mutation stage. Agent Framework checkpoints durable
task state after plan steps. That checkpoint is not an atomic transaction with
tool side effects.

Authentication has multiple enforcement points: NextAuth/auth FastAPI for the
chatbot, database-revalidated JWTs or static keys at Agent API Edge, and shared
service/MCP credentials inside the loopback stack. Loopback is placement, not
authorization. Ubuntu MCP's read-write host root and Docker socket make its
application policy and bearer enforcement host-security controls.

At the tool boundary, Agent Framework maintains separate primary and Browser
MCP connections, but exposes their tools to the generator through one model
tool loop. Transport success, tool success, and task verification are separate
evidence levels. They are not currently enforced by one common result schema.
Ubuntu and Browser MCPs also lack end-to-end `run_id` correlation, and Browser
MCP owns one process-global Chromium context rather than one task/session
context.

## 3. Verified facts

| Claim | Evidence | Confidence |
| --- | --- | --- |
| The root deployment is a coordinated set of single-host Compose projects, not one transactional release unit. | [`scripts/stack`](../../scripts/stack), service Compose files | High |
| The high-privilege host path gives Ubuntu MCP read-write `/` and the Docker socket. | [`ubuntu_mcp_server/docker-compose.yml`](../../ubuntu_mcp_server/docker-compose.yml) | High |
| Agent Framework separates planner, generator, and evaluator; only the generator has mutation tools. | [`agent-framework-service/task_runner.py`](../../agent-framework-service/task_runner.py), Agent definitions under `agent-framework-service/agents/` | High |
| Durable task checkpoints are step-granular, not transactionally coupled to external effects. | [`agent-framework-service/task_runner.py`](../../agent-framework-service/task_runner.py) | High |
| Gateway admission is idempotent by subject and idempotency key, while Gateway status is projected from Hatchet. | [`task-platform/task_platform/gateway/service.py`](../../task-platform/task_platform/gateway/service.py) | High |
| The platform path is operator-gated while the direct Agent Framework path remains active. | [`docs/agent-task-routing.md`](../../docs/agent-task-routing.md), chatbot route implementation | High |
| The chatbot now preserves ambiguous, attention, and report-delivery states instead of converting every unrecognized response to verified work. | [`chatbot/lib/task-status.ts`](../../chatbot/lib/task-status.ts) | High |
| Ubuntu MCP failures are encoded as JSON with `error`, `error_type`, `retryable`, and `suggestion`; the runner recognizes that shape. | [`ubuntu_mcp_server/server/main.py`](../../ubuntu_mcp_server/server/main.py), [`agent-framework-service/pipeline.py`](../../agent-framework-service/pipeline.py) | High |
| Browser MCP catches most tool exceptions and returns ordinary strings such as `browser error: ...`; the current runner failure parser does not classify that text as failure. | [`browser-mcp/browser_mcp_server.py`](../../browser-mcp/browser_mcp_server.py), [`agent-framework-service/pipeline.py`](../../agent-framework-service/pipeline.py) | High |
| Browser MCP uses one global Playwright browser/context/page set for all callers. | [`browser-mcp/browser_mcp_server.py`](../../browser-mcp/browser_mcp_server.py) | High |
| Agent Framework readiness is gated on the primary MCP connection; Browser MCP is represented by an advisory dependency health check. | [`agent-framework-service/app.py`](../../agent-framework-service/app.py), [`agent-framework-service/docker-compose.yml`](../../agent-framework-service/docker-compose.yml) | High |
| The documented function-invocation ceiling is explicit at 40 roundtrips by default and is classified as incomplete when exhausted. | [`docs/harness-invocation-budget.md`](../../docs/harness-invocation-budget.md), [`agent-framework-service/pipeline.py`](../../agent-framework-service/pipeline.py) | High |
| The nominal MCP "E2E" test uses local mocks and string assertions rather than exercising MCP initialization, tool listing, or a real tool call. | [`chatbot/tests/e2e/mcp-tool-routing.test.ts`](../../chatbot/tests/e2e/mcp-tool-routing.test.ts) | High |
| A reviewed live `git status` request failed twice with `dependency.unavailable`; a documentation task paused for 300 seconds after project preflight; a web-research task exhausted its invocation/time budget before producing a verified table. | Owner-visible chat transcripts reviewed 2026-12-29 (`Run git status in opt`, `Core Services Docs Update`, `Please run a web research`) | High for classification; Medium for root cause |
| Completed technology selection and execution traces had been mixed into active proposals. | prior contents of `.github/improvements`; moved records in [`docs/decisions`](../../docs/decisions) and [`docs/task-logs`](../../docs/task-logs) | High |

## 4. Contradictions and unknowns

| Contradiction or unknown | Consequence |
| --- | --- |
| The architecture baseline claims several Traefik routes, but Traefik configuration is outside this repository. Public exposure was not verified. | Loopback and bearer assumptions cannot be treated as proven. |
| `docs/dependencies.md` is not a complete inventory of the current Edge, Gateway, Hatchet, and Task Platform listeners. | Operators can miss dependencies or overstate port safety. |
| The prior database narrative and Compose port ownership around `:5433` require runtime reconciliation. | A source-only assessment cannot prove which chatbot database endpoint is active. |
| `/opt/core-services/chatbot/logs` was inaccessible during this review. | Actual task-log volume, terminal-status distribution, and failure frequency are unknown. |
| Cross-cutting and improvement documents can describe the same recovery policy without a single explicit replay procedure. | Operators can treat a durable checkpoint as safe replay even though an external effect may already have happened. |
| Gateway/Hatchet admission idempotency does not prove idempotency for host, browser, or external API effects. | Duplicate or stale attempts can still produce repeated mutations. |
| `mcp_bridge.py` says the bridge exposes three tools, but it registers seven task/chat/diagnostic tools. | Consumers and generated tool schemas can drift from operator documentation. |
| `run_id` reaches chatbot and Agent Framework traces but is explicitly not propagated to Ubuntu or Browser MCP. | A failed call can only be joined across MCP containers by timestamps, which is ambiguous under overlap. |
| The unstaged Core Services preflight change recognizes an explicit `Project root` before inventory, but the reviewed 2026-12-29 runtime failure predates proof that this correction is tested and deployed. | Do not count the worktree change as a platform fix until focused tests and a rebuilt synthetic task confirm it. |
| The live task examples are user-facing reports, not retained structured incident records. | The precise MCP tool, arguments, exception, retry count, and dependency state are not all recoverable after container-log rotation. |

## 5. Findings

| ID | Severity | Affected boundary | Evidence | Consequence | Recommendation |
| --- | --- | --- | --- | --- | --- |
| F1 | Critical | Ubuntu MCP to host | Read-write host root and Docker socket in Ubuntu MCP Compose | A policy or auth bypass is host compromise. | Preserve narrow policy; add denied-operation, credential-rotation, and effect-audit tests before expansion. |
| F2 | High | Generator to external effects | Step checkpoints in `task_runner.py`; no general effect transaction/fencing token | A recovered task may repeat a partially applied step. | Record an effect intent/result boundary and require inspection or idempotent operation before replay. |
| F3 | High | Internal/public ingress | Proxy topology is external to the repository; some internal APIs rely on loopback | A public route could bypass assumptions of local trust. | Produce a generated public-route inventory and fail security review if an unauthenticated internal service is exposed. |
| F4 | High | Deployment lifecycle | `scripts/stack rebuild` tears down before a successful build | A build/config failure can leave the platform down. | Build and validate images first; add release references and transactional rollback before teardown. |
| F5 | High | Gateway identity binding | Shared service token plus caller-supplied actor/subject in the Gateway contract | A trusted client can assert a stronger subject unless ingress is constrained. | Move identity binding into an authenticated mTLS/JWT or signed delegation envelope. |
| F6 | Medium | MCP credential scope | Ubuntu, Browser, and Agent Framework bridge share one bearer secret | One compromised consumer increases blast radius. | Use per-consumer credentials and rotation by service. |
| F7 | Medium | Chat task status | Poll termination can lack a terminal report; status parsers historically recognized only canonical success/failure strings. | A transport or ownership loss could be represented as a task outcome. | Preserve `unknown`, `attention`, and `delivery_failed`; do not infer success from HTTP or completion of polling. |
| F8 | Medium | Operations and release | Doctor checks health rather than authenticated task/model behavior; deployment is mutable by latest tags. | Healthy containers can still be functionally unusable or hard to roll back. | Add authenticated synthetic probes, immutable release references, and canary/rollback evidence. |
| F9 | Medium | Data lifecycle | Multiple Postgres stores have named volumes but no repository-backed restore proof. | A backup can exist without being recoverable. | Run isolated restore drills and record application-level checks. |
| F10 | Low | Documentation ownership | Completed decision and task-log documents were mixed with active proposals. | Active backlog status is noisy and drifts. | Keep only partial/superseded/reference proposals in `.github/improvements`; move accepted decisions and evidence. |
| F11 | High | MCP result boundary | Browser MCP returns plain error strings while Ubuntu MCP returns classified JSON; the failure detector recognizes the latter. | Failed browser calls can be ledgered and reported as successful transport/tool results, hiding evidence loss from retry policy and evaluation. | Define one versioned `ToolResult` envelope for every MCP. Fail closed when an envelope is malformed or absent; expose `ok`, `error_type`, `retryable`, `suggestion`, `effect_state`, and redacted evidence. |
| F12 | High | Browser session isolation | `BrowserManager` has one global browser, context, active tab, cookies, and storage namespace. | Overlapping tasks can navigate each other's tab, inherit authenticated state, or produce evidence from the wrong page. | Key contexts by authenticated subject + task/session; serialize or reject calls for a conflicting active browser owner; clear/expire state with an auditable lifecycle policy. |
| F13 | High | MCP readiness/capability binding | `/ready` gates on the primary MCP only; Browser MCP health is advisory and the planner's expected tools are not matched to an actual server/tool inventory at submission. | A task can be admitted as runnable and fail after model/budget spend because its required MCP peer or schema is unavailable. | Record a startup tool manifest per MCP. At admission, verify every planned non-optional tool/server is connected and return a retryable `capability.unavailable` before checkpointing execution. |
| F14 | High | Tool/MCP test contract | The tool-routing E2E test mocks both gateway execution and Agent Framework results; it does not initialize MCP, list tools, authenticate, or call either server. | Regressions in names, auth, session negotiation, schemas, and result envelopes can pass CI and fail only in production. | Add Docker-pinned contract tests against real Ubuntu and Browser MCP processes: 401, stale/expired session, list-tools, one read-only call, one denied call, and one typed failure per server. |
| F15 | Medium | Autonomous intervention policy | Project preflight errors are converted into a pause regardless of whether the blocker is a genuine user ambiguity or a deterministic dependency/configuration failure; the task then waits 300 seconds. | Explicitly scoped unattended work can spend its whole useful window appearing stalled or requesting impossible UI input. | Pause only for `needs_user` blockers. Return `capability.unavailable`, `auth.failed`, or `policy.denied` as immediate classified terminal/partial outcomes. Preserve an explicit-root override and test it through the MCP boundary. |
| F16 | Medium | Tool-call budgets and decomposition | Broad browser research can consume 40 model/tool roundtrips and 600 seconds per step before producing a final artifact; a higher budget can only move the failure point. | Repeated tasks burn model cost and time while returning no evidence, as shown by reviewed web-research runs. | Put extraction-batch limits in planner/tool contracts, persist intermediate evidence after each bounded batch, and fail with a resumable cursor when the budget is reached. Raise budgets only after measuring useful calls/effect, not total calls. |
| F17 | Medium | MCP observability | Ubuntu and Browser MCP do not receive `run_id`; the documentation recommends timestamp correlation. | Concurrent tasks make incident reconstruction and audit of a specific mutation ambiguous. | Pass `run_id`, `task_id`, `session_id`, and `step` as request metadata/headers (never tool arguments), and log the same correlation envelope at server receipt, tool start, tool finish, and policy decision. |

## 6. Scorecard

| Dimension | Score | Evidence and rationale |
| --- | ---: | --- |
| Boundary clarity | 3/5 | Main service ownership is explicit, but public proxy and caller-supplied identity boundaries are outside or weakly enforced. |
| Security and least privilege | 2/5 | MCP/tool separation is useful, but Ubuntu MCP is host-equivalent and the common secret increases blast radius. |
| Reliability and recovery | 2/5 | Sessions and steps survive restarts, but side-effect replay, stale-worker fencing, and release rollback are incomplete. |
| Data ownership and lifecycle | 3/5 | State owners are clear and volumes are separate; backup/restore, migration drill, and database endpoint provenance are incomplete. |
| Operability | 3/5 | Ordered lifecycle commands, doctor checks, and trace IDs exist; deployment preflight and authenticated probes are still maturing. |
| Observability | 3/5 | Correlation IDs and bounded project logs exist, but end-to-end status, cost, and recovery evidence are not one auditable record. |
| Evolvability | 3/5 | Typed Gateway contracts and separate projects help, but source, config, and docs must change together and compatibility policy is implicit. |
| Performance and efficiency | 3/5 | Work is bounded and stepwise, but concurrency, stall, token, and cost thresholds need stronger measured gates. |
| Testability | 2/5 | Unit and service tests are strong around selected parser cases, but the nominal tool-routing E2E is mock-only and does not validate real MCP auth, negotiation, schemas, result envelopes, or browser session isolation. Stale-effect and restore tests are also incomplete. |
| Complexity proportionality | 3/5 | Most components preserve a distinct capability or fault boundary, while repeated lifecycle and shared-database coupling need simplification. |

## 7. Options

### A. Harden the current architecture

Keep the current service topology. Define stricter status, replay, and typed
MCP result contracts; add required-tool preflight and independent server
readiness; tighten per-service identity and secrets; isolate Browser MCP state
by task; and prove backup, ingress, stale-worker, and real tool-transport failure
behavior. This preserves working capabilities and adds no new state store.

### B. Selective simplification

Reduce duplicated lifecycle and contract translation around the direct and
platform task paths, standardize a shared tool-result schema plus health,
logging, release, and secret configuration, and retire the direct path only
after canary coverage proves equivalent behavior. A common typed MCP adapter
can be shared without merging the high-privilege Ubuntu and stateful Browser MCP
services. Keep Agent Framework, Task Gateway, Hatchet, MCP services, and
persistence ownership separate.

### C. Strategic redesign

Replace loopback-trusted service identity and the legacy/platform split with an
authenticated task API, worker lease/effect fencing, versioned immutable
releases, and an isolated effect broker. The same redesign could move MCP
execution behind a policy-enforcing tool gateway with per-tenant credentials and
ephemeral browser contexts. Consider it only if requirements demand multi-host
scheduling, strict tenant isolation, or exactly-once external effects.
Kubernetes, a service mesh, queues, and another database are not justified
today.

## 8. Recommendation

Select **Option A now**, with targeted Option B simplification after gates pass.
It addresses demonstrated risks without replacing the working model or adding
infrastructure.

For tool calling specifically, the selected option is a shared contract rather
than a new MCP gateway: standardize results and correlation at the harness
adapter, keep Ubuntu and Browser enforcement local to their services, and make
task admission capability-aware. This is smaller than a new execution broker
while fixing the current ambiguity about whether a tool call actually failed.

### Implemented in this change set

1. **Task status contract hardening**: canonical reports can produce
   `attention` and `delivery_failed`; leading whitespace is tolerated; delivery
   failure takes precedence over a narrated PASS. Unknown prose still remains
   `unknown`.
   - Boundary change: status is evidence-classification, not model narration.
   - Migration/rollback: additive parser changes; revert the parser/test patch.
   - Acceptance: focused unit tests pass for all terminal and ambiguous states.
2. **Documentation ownership cleanup**: completed Hatchet selection moved to
   `docs/decisions`; execution traces moved to `docs/task-logs`; active
   `.github/improvements` no longer implies those records are open work.
   - Migration/rollback: update links and move records back if the policy changes.
   - Acceptance: no links under the repository target the old locations.
3. **Recovery contract documentation**: document step-granularity replay and
   cancellation semantics in the product-facing durable-work guide.
   - Acceptance: operators and agents are instructed to inspect ambiguous
     external effects before retry or continuation.
4. **Deployment preflight**: add read-only validation to the stack lifecycle
   before destructive rebuild/start work.
   - Acceptance: invalid Compose configuration, missing referenced local
     files, and actionable port conflicts fail before deployment changes.

### Required tool/MCP hardening

1. **Typed result envelope for every MCP**:
   - Concrete problem: Browser MCP returns plain error strings; the runner's
     structured error checks are therefore blind to those failures.
   - Contract change: every tool returns `ok`, `error_type`, `retryable`,
     `suggestion`, `effect_state`, and bounded evidence. The MCP adapter rejects
     malformed/missing envelopes and never equates HTTP/MCP success with tool
     success.
   - Migration/rollback: add an adapter supporting the legacy Ubuntu and
     Browser forms during rollout, then remove legacy-string handling after
     every server and canary is on the new version. Roll back the adapter and
     server version together.
   - Security/failure effects: policy denials become explicit non-retryable
     failures; no larger privilege scope is introduced.
   - Cost/dependencies: schema + adapter + test changes only.
   - Acceptance: fault injection proves both MCPs classify transport, policy,
     timeout, partial, success, and ambiguous-effect outcomes identically.
   - Defer trigger: keep only behind one release only if it has no production
     browser tool use; current evidence does not support that deferral.
2. **Capability-aware admission and readiness**:
   - Contract change: each MCP publishes its tool names/schema version;
     Agent Framework maintains connected, unavailable, and stale-schema states
     per server. Tasks requiring an unavailable tool stop before execution.
   - Migration/rollback: expose manifests beside existing `/health`, preserve
     current readiness until real canaries prove the manifest, then make
     required tools gating.
   - Acceptance: stop Browser MCP and submit a browser-required plan; no model
     generation or host mutation starts, and the task reports
     `capability.unavailable` with safe retry guidance.
3. **Task-scoped browser state and correlation**:
   - Contract change: Browser MCP selects an ephemeral context by subject +
     task/session and receives `run_id`, `task_id`, `session_id`, and step as
     correlation metadata.
   - Migration/rollback: default to a process-wide legacy context during a
     compatibility window; enable task-scoped contexts by feature flag and
     delete contexts after TTL or task terminal state.
   - Acceptance: two concurrent tasks cannot inspect or alter each other's
     tabs/cookies; logs join one call through all services by `run_id`.
4. **Real MCP contract tests**:
   - Replace the mock-only routing test with service-pinned Docker tests that
     authenticate, negotiate a streamable-HTTP session, list tools, call one
     read-only tool, trigger one policy denial, and trigger one application
     failure from each MCP.
   - Acceptance: stale schemas, wrong auth, session expiry, wrong tool names,
     browser string errors, and missing `run_id` fail CI.

The decision changes if the stack becomes public multi-tenant, exactly-once
external mutations become a product guarantee, or the operator accepts the cost
of operating a stronger durable-execution platform.

## 9. Roadmap

### Now

| Item | Acceptance criteria | Dependencies |
| --- | --- | --- |
| Ship the conservative task status parser. | Unit tests cover PASS/PARTIAL/FAIL, cancellation, attention, delivery failure, and unknown prose. | Chatbot unit suite |
| Complete stack preflight. | Invalid config, missing referenced files, and conflicting ports stop `start`/`rebuild` before teardown. | Docker Compose and shell test environment |
| Publish durable-work recovery guidance. | Root README and architecture links resolve; retry/inspection rules are explicit. | Source docs |
| Generate an external ingress inventory. | Every public route, upstream auth, and destination port is recorded and reviewed. | Access to Traefik configuration |
| Standardize MCP result envelopes. | Ubuntu and Browser failures map to the same typed states; malformed or legacy failure text cannot be classified as success; migration adapter is tested. | Ubuntu and Browser server changes; harness adapter |
| Gate task execution on required tool capability. | Browser/primary MCP loss blocks dependent admission before generator/model work, with a retryable classification. | Per-server manifests and readiness state |
| Correct false intervention and explicit-root handling. | A valid explicit `Project root` resolves directly; only a genuine `needs_user` condition pauses; dependency/policy failures terminate with typed evidence. | Focused preflight tests and rebuilt harness |
| Replace mock-only MCP routing coverage. | CI initializes and calls real Ubuntu/Browser MCP transports, including denial and error envelopes. | Docker-pinned test utility and disposable service config |

### Next

| Item | Acceptance criteria | Dependencies |
| --- | --- | --- |
| Add per-service MCP credentials. | One consumer key cannot authenticate another; old key rotation is rehearsed. | Secret provisioning and stack restart |
| Add authenticated doctor probes. | Invalid credentials fail; valid model and task smoke paths return truthful terminal evidence. | Non-secret test credentials |
| Prove DB and service restore. | Restore into isolated volumes, pass readiness, and preserve representative session/task records. | Backup location and restore runbook |
| Bind Gateway subject identity. | A service cannot assert another subject without a verifiable delegation proof. | Edge/auth contract |
| Isolate Browser MCP state by task. | Two concurrent tasks cannot share tabs, cookies, or storage state; expired state is purged. | Subject/task identity in tool metadata |
| Propagate and retain tool-call correlation. | `run_id`, `task_id`, `session_id`, and step appear at chatbot, harness, MCP receipt, tool result, and incident export. | Header/metadata contract and redaction policy |

### Later

| Item | Acceptance criteria | Dependencies |
| --- | --- | --- |
| Fence stale external effects. | Superseded attempts cannot commit a mock effect and late results are rejected. | Gateway/Hatchet fencing design |
| Retire or unify the direct task path. | Canary and failure matrix match the selected supervisor for all supported capabilities. | Gate and rollback evidence |
| Versioned image promotion. | Release references are immutable and a rehearsed rollback restores the previous stack. | Registry/build policy |

## 10. Validation plan

- **Unit:** run the Docker-pinned `chatbot-unit` suite for task-status parsing and
  ensure unknown prose, attention, and delivery failure remain conservative.
- **Script:** run shell syntax validation and `./scripts/stack preflight`; confirm
  invalid config/missing file simulations fail without stopping containers.
- **Ingress probe:** compare checked-in port assumptions against active Traefik
  routes and synthetic authenticated/unauthenticated requests.
- **Cancellation injection:** cancel at queued, planning, and tool-active phases;
  assert the UI distinguishes requested from terminal and does not imply undo.
- **Crash recovery:** terminate the worker after an external effect but before a
  step checkpoint; verify the retry is blocked or explicitly marked unsafe.
- **Fencing:** start a replacement worker and attempt a late effect/result from
  the stale worker; both must be rejected.
- **Persistence rehearsal:** restore each named database into isolated volumes,
  start only its owner services, and verify representative records.
- **Rollback:** build a candidate stack, force a preflight or post-build failure,
  and prove the previous running release remains available.
- **MCP schema/transport:** initialize both real streamable-HTTP MCP sessions,
  list tools, call read-only tools, inject 401, stale session, policy denial,
  timeout, and malformed result; assert typed terminal classification.
- **Capability failure:** stop Browser MCP, submit a task whose plan requires a
  browser tool, and prove the task does not enter generator execution or spend
  model/tool budget.
- **Browser isolation:** run two concurrent sessions in different task contexts,
  navigate each to distinct pages, switch tabs/cookies, and verify neither can
  observe the other's state; force TTL cleanup and verify storage removal.
- **False pause:** submit an explicit-root task with no project ambiguity, plus
  separate MCP unavailable and policy-denied cases. The first executes; the
  latter two terminate immediately with typed errors and never enter the
  300-second human-wait state.
- **Budget recovery:** exhaust a browser research batch deliberately, assert
  the persisted extraction cursor/evidence is resumable, and retry from the
  cursor without repeating completed calls.

## 11. Questions for the owner

1. Which Traefik paths are actually public, and which upstreams have independent
   authentication?
2. Is public multi-tenant isolation a target, or is this intentionally an
   operator-oriented single-tenant host?
3. Which effects must be exactly once, and which may be safely repaired by
   inspection and compensation?
4. What recovery time and data-loss objectives should the database backup and
   release rollback processes meet?
5. Is the live `:5433` endpoint intentionally shared by LiteLLM and chatbot data,
   or is the checked-in environment intended to point the chatbot elsewhere?
6. May two durable tasks ever share Browser MCP cookies or authenticated storage,
   or should every task/session receive an isolated browser context?
7. Is the supported browser-state lifetime zero after a task, bounded by task
   TTL, or explicitly persistent for authenticated human workflows?
8. Which tools are mandatory at task admission, and which are optional
   capabilities that may return a truthful partial result?
9. What maximum number of browser/network tool calls and persisted evidence
   records per step is acceptable before work must be checkpointed and resumed?
