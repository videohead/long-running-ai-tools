# Core Services Architecture Improvement Assessment

Status: **Implemented in part — hardening plan adopted**

This assessment reviews the repository, implementation documentation, proposal
history, recent task-related commits, and available task evidence. It separates
checked-in intent from runtime observation. The live stack was not changed
during review.

## 1. Executive verdict

Core Services has the right product shape for durable project work: a chat
identity, a staged Agent Framework pipeline, checkpointed session state, a
privileged but separate host-tool service, and an operator-gated Hatchet path.
The largest risk is not service count. It is the gap between durable state and
safe replay of external side effects. A restart can recover plan state while
repeating filesystem, Docker, or browser mutations whose original attempt did
not finish checkpointing.

The recommended path is current-state hardening, not a redesign: make ambiguous
status explicit, define the replay/cancellation boundary, add read-only
deployment preflight and functional probes, and verify backup, external ingress,
and stale-worker fencing before widening Hatchet cutover. A larger runtime
replacement is justified only by explicit multi-host, strict multi-tenant, or
exactly-once external-effect requirements.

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
| Testability | 3/5 | Unit, service, E2E, and canary runners exist; stale-effect, rollback, restore, and real ingress failure tests are incomplete. |
| Complexity proportionality | 3/5 | Most components preserve a distinct capability or fault boundary, while repeated lifecycle and shared-database coupling need simplification. |

## 7. Options

### A. Harden the current architecture

Keep the current service topology. Define stricter status and replay contracts,
add preflight/health/rollback checks, tighten per-service identity and secrets,
and prove backup, ingress, and stale-worker failure behavior. This preserves
working capabilities and adds no new state store.

### B. Selective simplification

Reduce duplicated lifecycle and contract translation around the direct and
platform task paths, standardize health, logging, release, and secret
configuration, and retire the direct path only after canary coverage proves
equivalent behavior. Keep Agent Framework, Task Gateway, Hatchet, MCP services,
and persistence ownership separate.

### C. Strategic redesign

Replace loopback-trusted service identity and the legacy/platform split with an
authenticated task API, worker lease/effect fencing, versioned immutable
releases, and an isolated effect broker. Consider a new durable runtime only if
requirements demand multi-host scheduling, strict tenant isolation, or exactly
once external effects. Kubernetes, a service mesh, queues, and another database
are not justified today.

## 8. Recommendation

Select **Option A now**, with targeted Option B simplification after gates pass.
It addresses demonstrated risks without replacing the working model or adding
infrastructure.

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

### Next

| Item | Acceptance criteria | Dependencies |
| --- | --- | --- |
| Add per-service MCP credentials. | One consumer key cannot authenticate another; old key rotation is rehearsed. | Secret provisioning and stack restart |
| Add authenticated doctor probes. | Invalid credentials fail; valid model and task smoke paths return truthful terminal evidence. | Non-secret test credentials |
| Prove DB and service restore. | Restore into isolated volumes, pass readiness, and preserve representative session/task records. | Backup location and restore runbook |
| Bind Gateway subject identity. | A service cannot assert another subject without a verifiable delegation proof. | Edge/auth contract |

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
