# Core Services Architecture Baseline

Last verified from repository source: 2026-12-28

## Purpose and evidence policy

This document is the common baseline for architecture assessments of
`/opt/core-services`. It describes the repository's current implementation,
not an aspirational redesign. Use it to give multiple planning agents the same
starting facts and evaluation boundaries.

Product intent: provide long-running chat sessions that implement and verify
real project work. Chat identity and durable task state carry planning, host
tools, validation, partial results, and continuation across turns. The
architecture must not equate HTTP success or model narration with completed
project work. See
[`docs/long-running-project-work.md`](../docs/long-running-project-work.md).

Evidence precedence for resolving conflicts:

1. Compose manifests and stack lifecycle scripts
2. Application routes, clients, and service entrypoints
3. Service-scoped deployment documentation
4. Cross-cutting architecture documentation
5. Historical redesign notes

Treat runtime state as a separate evidence class. A manifest proves intended
configuration; only health endpoints, container inspection, logs, and synthetic
requests prove what is currently deployed and working.

## Executive summary

The platform is a single-host, Docker-only agent system organized as independent
Compose projects. Three client harnesses are supported: the Next.js `/chatbot`,
Open WebUI, and a direct GitHub Copilot BYOK provider. The chatbot retains its
browser session and delegation route. The Docker-managed Agent API Edge
authenticates Open WebUI and Copilot clients and exposes both LiteLLM model IDs
and a virtual `core-services-agent` durable-work model. LiteLLM is the shared
OpenAI-compatible model gateway for all three paths. Microsoft Agent Framework owns
long-running, multi-stage work and invokes two MCP peers: an Ubuntu host-control
service and a headless browser service. Agent sessions and semantic memory are
split behind HTTP APIs backed by a dedicated pgvector PostgreSQL instance.
Authentication is handled by a separate FastAPI service and PostgreSQL
database. Hatchet and the Task Platform now provide a managed, operator-gated
durable-task path with admission, queueing, checkpoints, status projection, and
recovery. The configured platform operator can route full host/browser-capable
MAF work through Hatchet using `agent_v1`; `normalize_v1` remains as a
direct/LangGraph smoke workflow. Other users remain on the legacy Agent
Framework task path. Traefik, located outside this directory, terminates
public TLS and forwards selected routes to loopback services.

Deterministic project profiles provide stable IDs, canonical `/opt` roots,
architecture, runtime shape, instruction files, and Docker validation strategy.
Durable task JSONB is authoritative execution context. Scoped pgvector memory
adds reusable facts and verified summaries with age, TTL, revision, confidence,
deduplication, and purge controls; it does not identify projects or override
profiles.

The architecture is intentionally modular but is not a distributed cluster. It
relies heavily on host loopback, `network_mode: host`, local Docker volumes, and
a privileged host-control MCP container. Its principal design questions are
therefore trust boundaries, service ownership, failure semantics, durable task
recovery, and whether the number of independently operated processes is buying
enough isolation to justify the coupling and operational cost.

## System context

```mermaid
flowchart LR
    User[User browser] --> Traefik[Traefik TLS and routing]
    OpenWebUI[Open WebUI] --> Traefik
    Copilot[GitHub Copilot BYOK] --> Traefik
    Traefik --> Web[Chatbot web :3000]
    Traefik -->|/agent-api-edge| Edge[Agent API Edge :8030]
    Traefik --> AF[Agent Framework API :8000]
    Traefik --> AFMCP[Agent Framework MCP :8642]
    Traefik --> FB[File Browser :8090]

    Web --> Auth[Auth FastAPI :8002]
    Auth --> AuthDB[(Auth PostgreSQL :5434)]
    Web --> ChatDB[(Chat database on :5433)]
    Web --> LLM[LiteLLM :4200]
    Web --> AF

    Edge --> Auth
    Edge --> LLM
    Edge --> AF

    AF --> LLM
    AF --> Sessions[Session API :8012]
    AF --> Memory[Memory API :8003]
    AF --> Ubuntu[Ubuntu MCP :8001]
    AF --> Browser[Browser MCP :8010]
   AF -. operator-gated admission .-> Gateway[Task Gateway :8020]
    Gateway --> Hatchet[Hatchet control and workers]
   Hatchet -. agent_v1 supervises .-> AF
   AF -. langgraph_v1 child task .-> Gateway
    Hatchet --> Checkpoints[(LangGraph checkpoint DB)]
    Sessions --> VectorDB[(Agent pgvector :5435)]
    Memory --> VectorDB

    LLM --> Models[Local, LAN, or remote model providers]
    Ubuntu --> HostFS[Host filesystem via /host]
    Ubuntu --> DockerSock[Host Docker socket]
    Browser --> Chromium[Headless Chromium]
    FB --> HostOpt[/opt bind mount]
    FB --> AuthDB
```

Traefik and model-serving projects are dependencies but are not owned or
lifecycle-managed by `/opt/core-services/scripts/stack`. Agent API Edge is
owned by the stack script; it is loopback-only at the container/service level.
Traefik publishes the reviewed HTTPS path
`https://videohead.duckdns.org/agent-api-edge` and strips that prefix before
forwarding to `127.0.0.1:8030`.

## Service ownership and responsibilities

| Project | Owned processes | Primary responsibility | Persistence | Important dependencies |
| --- | --- | --- | --- | --- |
| `chatbot` | Next.js web, auth FastAPI, auth PostgreSQL | User sessions, chat UI, model interaction, delegation, application-owned tools | Chat data on the PostgreSQL server at `:5433`; auth data at `:5434`; bind-mounted logs | LiteLLM, Agent Framework, Traefik |
| `litellm` | LiteLLM proxy, PostgreSQL | OpenAI-compatible model inventory, routing, provider credentials, spend/usage data | `litellm_postgres_data` | Model providers and deployments |
| `agent-framework-service` | Harness API, MAF MCP bridge, session API, memory API | Plan, execute, evaluate, checkpoint, expose long-running tasks and external MCP access | Sessions and memory in agent pgvector DB; embedding-model cache in a volume; MCP key in a host file | LiteLLM, Ubuntu MCP, Browser MCP, agent vector DB |
| `agent-api-edge` | Authenticated external facade | Authenticated OpenAI-compatible model proxy for Open WebUI/Copilot plus optional durable Agent Framework delegation; static-key or chatbot-auth bearer credentials | Agent task state remains in the session API; model usage remains in LiteLLM | Auth FastAPI, LiteLLM, Agent Framework |
| `agent-vector-db` | pgvector PostgreSQL | Durable Agent Framework session state and semantic memory | `agent_vector_postgres_data` | None beyond local secret file |
| `ubuntu_mcp_server` | Streamable HTTP MCP server | Policy-controlled filesystem mutation, command execution, package/system inspection, Docker CLI, skills, and background jobs | Named MCP data volume; independent host filesystem and Docker mutations | Host filesystem and Docker daemon |
| `browser-mcp` | FastMCP and Playwright/Chromium | Stateful web navigation, extraction, interaction, screenshots, PDFs, browser storage | Bind-mounted browser artifacts under `data/` | Shared MCP bearer-key volume |
| `hatchet-control` | Hatchet Lite and PostgreSQL | Durable workflow control plane for the operator-gated platform task path | Hatchet PostgreSQL volume | Agent Framework Gateway/worker clients |
| `task-platform` | Gateway, worker, and checkpoint PostgreSQL | Task admission, service authorization, queueing, constrained execution, projection, and recovery | Gateway and checkpoint PostgreSQL volumes | Hatchet control plane, Agent Framework Gateway token |
| `filebrowser` | Custom File Browser image | Human file management over `/opt` using chatbot credentials | Local File Browser database/config and host files | Auth PostgreSQL, Traefik |
| `scripts` | Shell lifecycle controller | Ordered start, stop, teardown, and status across Compose projects | None | Docker Compose and local images |
| `docs` | Cross-cutting documents | Operational and architectural guidance | Git files | Must be reconciled with source |

## Primary request paths

### Ordinary chat completion

1. The browser reaches the Next.js application through Traefik.
2. NextAuth verifies credentials through the auth FastAPI service.
3. The chat route resolves a model and calls LiteLLM through its OpenAI-compatible API.
4. The AI SDK executes chatbot-owned tools in the web process.
5. Chat messages and metadata are persisted to the chat database.

### External OpenAI-compatible client completion

Open WebUI or an OpenAI-compatible Copilot harness can use the edge's
`/v1/chat/completions` endpoint instead of the chatbot. Real models returned by
the edge are forwarded to LiteLLM for the client's native tool/harness loop;
the virtual `core-services-agent` model submits durable Agent Framework work.
The edge accepts either an explicitly configured static key or a chatbot JWT,
revalidates JWT authorization against the current auth database row, uses the
chatbot database user ID as the common subject, and never exposes the internal
LiteLLM key. Agent task polling, resume, cancellation, and progress remain
subject-owned. Session identity is supplied by `X-Agent-Session-Id`/body
metadata when available and otherwise derived from the authenticated principal
and first user message.

### Delegated host or research work (legacy production path)

> "Legacy" here distinguishes the direct Agent Framework task supervisor from
> the newer operator-gated Task Gateway/Hatchet supervisor. It is still an
> active production path, not a historical or retired endpoint.

1. The model calls the chatbot-owned `delegateToAgentFramework` tool.
2. The chatbot submits an asynchronous task to `POST /tasks`, keyed by the chat
   session and a per-delegation run ID, then polls the session task endpoint.
3. Agent Framework runs a tool-free planner, tool-enabled generator, and
   tool-free evaluator with separate stage clients and bounded execution.
4. The generator invokes Ubuntu and Browser MCP tools directly. LiteLLM performs
   inference only; it does not execute these tools.
5. Task state is checkpointed through the session API. Relevant semantic memory
   is retrieved from the memory API.
6. The chatbot reports completion, failure, cancellation, or timeout. HTTP 200
   alone is not evidence that requested work completed.

`POST /chat` and `/route` use one planner → generator → evaluator pipeline.
The durable `/tasks` runner uses the same stage agents but invokes the
generator once per plan step and checkpoints after each step. See
[`docs/pipeline-stages.md`](../docs/pipeline-stages.md) for budgets, per-step
prompt composition, stage isolation, and trace events.

Agent Framework also retains synchronous `/chat` and `/route` APIs and exposes
itself to external MCP clients through the bearer-protected bridge on `:8642`.

### Conditional Task Platform path (operator-gated cutover)

The chatbot client and Agent Framework contain a second contract:
`POST /platform/tasks` followed by subject-scoped polling of
`GET /platform/tasks/{session_id}`. Agent Framework sends a typed workflow
request through the Task Gateway; the Gateway journals admission, applies
shared-token and actor/subject checks, and submits the work to Hatchet. The
worker can supervise a full MAF task with `agent_v1`, or execute the retained
direct/LangGraph-backed `normalize_v1` smoke workflow. It projects
status/events, audits cancellation, and recovers mapping after selected
admission failures.

This path is managed by `scripts/stack` and is enabled for user IDs in
`CHATBOT_PLATFORM_OPERATOR_USER_IDS`. The live deployment routes that operator's
`delegateToAgentFramework` calls through Hatchet, and persisted Gateway and
chatbot evidence shows the path has processed tasks. `agent_v1` submits an
authenticated, idempotent inner MAF `/tasks` run and projects its final
evaluator evidence through Hatchet and the Gateway. Other users remain on the
legacy `/tasks` path. `normalize_v1` reaches LangGraph when its engine is
explicitly `langgraph`; `agent_v1` uses MAF step checkpoints and its generator
may submit a separate, lineage-preserving `langgraph_v1` child task. See
[`docs/agent-task-routing.md`](../docs/agent-task-routing.md) for diagrams and
extension rules. Stale-worker fencing for arbitrary non-idempotent external
effects remains a separate reliability concern.

### Host mutation path

The highest-privilege path is Agent Framework to Ubuntu MCP. The Ubuntu MCP
container runs unprivileged and read-only at the container layer, but mounts the
host root read-write at `/host` and the Docker socket. Application policy,
command filtering, path controls, Docker container protection, and the MCP
authentication boundary are therefore primary controls; container isolation is
not the effective security boundary for host mutation.

## Data and state ownership

| State | Owner | Store | Lifecycle concern |
| --- | --- | --- | --- |
| Chat conversations and application records | Chatbot | PostgreSQL reachable on `:5433` | Shares infrastructure with the LiteLLM Compose database container but uses a separate database/user |
| Users, password hashes, and authorization state | Auth FastAPI | Dedicated auth PostgreSQL `:5434` | Also consumed by File Browser's custom authentication method; no refresh-token or API-key routes are implemented in the auth service |
| Model configuration, routing, spend | LiteLLM | LiteLLM PostgreSQL `:5433` | Proxy and chatbot data share one PostgreSQL server failure domain |
| Agent task/session checkpoints | Session API | Agent pgvector PostgreSQL `:5435` | Session API is intended to be the only direct session-database client |
| Project profiles | Agent Framework source + task JSONB | `project_profiles.py`, `TaskState.project_profiles` | Stable operational taxonomy; source change and harness rebuild required |
| Semantic memory | Memory API | Agent pgvector PostgreSQL `:5435` | Scoped by user/project/session/task; TTL, revision, confidence, dedupe, and purge controls |
| MCP bearer secret | Agent Framework secret initializer | Host file `agent-framework-service/.env.mcp-bridge` | Shared by all MCP consumers as a read-only mount; consumers must reload after rotation |
| Browser artifacts and auth state | Browser MCP | `browser-mcp/data` bind mount | Stored browser state can contain authenticated sessions |
| Host project files | Host and Ubuntu MCP/File Browser | `/opt` and host root | Mutations outlive containers and may be partially applied on task failure |
| Hatchet runs and Task Platform mappings | Gateway/worker | Separate Hatchet, Gateway, and LangGraph PostgreSQL stores | Managed with the core stack; authoritative for operator-gated platform tasks |

## Deployment and networking model

- Every service is Docker-only; source is generally baked into images, so source
  edits require rebuild and recreation unless a manifest explicitly bind-mounts it.
- Projects remain separate Compose applications. The stack script coordinates
  them but does not merge networks, ownership, or release versions.
- Most application integration uses host loopback. The chatbot and Agent
  Framework use host networking; other services publish loopback-only ports.
- LiteLLM additionally joins the external `ai-mesh` network for model-side
  integrations.
- The chatbot and Agent Framework use LiteLLM as one OpenAI-compatible model
  access path. Named local and remote models remain different provider routes
  behind that gateway.
- The stack start sequence is: Hatchet control plane and token provisioning,
  Task Platform databases/worker/Gateway, LiteLLM DB, LiteLLM, agent vector DB,
  MCP key provisioning, Ubuntu MCP, Browser MCP, session and memory APIs,
  Agent Framework, Agent Framework MCP bridge, auth DB, auth API, chatbot web,
  then Agent API Edge. The stack's start, stop, restart, build, rebuild, down,
  status, and doctor operations include the edge container.
- The stack script does not build, pull, recreate, or manage Traefik and model
  servers. Deployment and lifecycle are therefore separate concerns.
- `hatchet-control` and `task-platform` retain focused project control scripts,
  but the root stack script owns their integrated start, stop, status, and down
   lifecycle. The operator cutover supports full MAF capability through
   `agent_v1`; non-platform users still use the legacy path.

## Security boundaries

1. **Public ingress:** Traefik is the TLS and route boundary. Public routing is
   configured outside this directory and must be reviewed with this architecture.
2. **User identity:** Chatbot authentication is delegated to FastAPI and its
   dedicated database. File Browser separately trusts the same user records.
   The external edge can additionally accept deployment-owned static keys;
   chatbot JWTs are checked against the current authorization row rather than
   treated as valid indefinitely.
   Registration currently creates unauthorized users and NextAuth rejects those
   users through `/api/verify`; however, the login/token endpoints and JWT
   fallback secret configuration require hardening before they are treated as a
   complete authorization boundary.
3. **Model access:** Chatbot and Agent Framework authenticate to LiteLLM; provider
   keys are mounted into LiteLLM from host-managed files. Agent API Edge mounts
   a read-only LiteLLM client key and replaces external `user` values with the
   authenticated edge subject for model-attribution purposes. External clients
   receive only their edge bearer credential and cannot use that credential
   directly against an internal LiteLLM endpoint.
4. **MCP access:** All three MCP servers — Ubuntu MCP, Browser MCP, and the
   external Agent Framework MCP bridge — enforce the same shared bearer secret
   and fail closed when it is absent. The key is a host file bind-mounted
   read-only into each consumer. Ubuntu MCP keeps `/health` and `/policy`
   readable without the key so stack health checks do not need it.
5. **Host control:** Ubuntu MCP policy is the principal control over a read-write
   host mount and Docker socket. Treat a policy bypass as host compromise.
6. **Task admission:** The Task Platform Gateway authenticates service clients
   with a shared bearer token and scopes objects by actor/subject headers. The
   headers are caller-supplied identities, and the MAF platform routes accept a
   caller-provided `subject_id`. The chatbot supplies its authenticated user ID,
   but direct clients still require a trusted ingress or independent identity
   binding.
7. **Host-control policy:** Ubuntu MCP loads an operator policy file and exposes
   its effective policy through a read-only HTTP endpoint. This improves
   inspectability, but does not reduce its read-write host and Docker-socket
   privileges.
8. **Human file access:** File Browser serves all of `/opt`, depends on custom
   auth integration, and is based on an archived upstream project. Keep it behind
   independent proxy authentication and leave command execution disabled.
9. **Internal APIs:** Several loopback APIs have no independent application auth.
   Loopback is a deployment boundary, not tenant isolation. Public Traefik routes
   to such APIs materially change the threat model.
10. **External client edge:** Port `8030` enforces static bearer keys or
    database-revalidated chatbot JWTs before any model or task operation. Real
    model requests retain the Open WebUI/Copilot client tool loop; the virtual
    `core-services-agent` request route enforces per-subject durable task
    ownership. Binding `0.0.0.0` or publishing the port requires a firewall,
    trusted reverse proxy, TLS, and credential-rotation plan.

## Reliability and observability

Strengths:

- Health checks and ordered startup exist for core dependencies.
- Delegations carry a run ID across chatbot and Agent Framework logs.
- Long-running tasks expose submit, poll, pause, resume, and cancel operations.
- Agent state is checkpointed independently of the orchestrator process.
- Planner, generator, and evaluator failures are separated; malformed planner
  output retries and can degrade to a one-step execution plan.
- Logs are structured or bounded by Docker rotation in the principal services.

Limitations and open questions:

- A process restart can preserve task state, but execution re-adoption and exact
  once-only side effects need explicit verification. Durable state is not the
  same as durable execution.
- The stack script leaves already-started services running after a failed start;
  this is diagnosable but not transactional rollback.
- Browser state is shared within the Browser MCP process, so concurrent task and
  session isolation should be assessed.
- LiteLLM, chat data, and auth data are split logically but some share a host and
  PostgreSQL container or host-level failure domain.
- Model readiness, tool capability metadata, and runtime capability can diverge;
  synthetic probes remain necessary.
- There is no cluster scheduler, service mesh, or centralized policy engine.
  Hatchet supplies a managed PostgreSQL-backed work queue for the operator-gated
  platform path, while the legacy in-process Agent Framework task runner remains
  authoritative for host/browser-capable work and non-platform users. The design
  should be judged as a single-host platform.

## Architectural strengths

- Clear inference/tool separation: LiteLLM routes models; Agent Framework owns
  orchestration; MCP services own capabilities.
- High-risk host and browser capabilities are outside the web frontend.
- Staged generation makes plans and evaluation explicit and independently bounded.
- Session and memory APIs isolate persistence code from the harness.
- Independent Compose projects allow targeted rebuilds and failure inspection.
- Loopback binding limits accidental LAN exposure for most internal services.
- One authenticated OpenAI-compatible surface supports chatbot-adjacent clients
  without exposing LiteLLM's internal credential or the unauthenticated Agent
  Framework loopback API.
- The repository includes lifecycle, diagnostics, and cross-service tracing tools.

## Risks and decision points for review

Assessors should prioritize these rather than proposing cosmetic reorganizations:

1. **Agent Framework API authorization:** determine which HTTP and MCP clients
   may submit mutating work and where authorization is enforced.
2. **Ubuntu MCP privilege:** bearer authentication is now enforced, so the open
   questions are policy enforcement, audit completeness, and whether the Docker
   socket and read-write host-root mount can be narrowed.
3. **Durable execution semantics:** define restart recovery, idempotency,
   side-effect recording, retries, and ownership of abandoned tasks.
4. **Session and concurrency isolation:** define identities and collision rules
   across chatbot, external MCP clients, browser state, and task runners.
5. **Service granularity:** decide whether four processes from one Agent Framework
   image provide useful fault/security isolation or unnecessary operational load.
6. **Persistence topology:** evaluate backup, restore, migration, and blast radius
   across the three PostgreSQL endpoints and shared database container.
7. **File Browser future:** retain and harden, replace, or remove the archived
   dependency and custom authentication fork.
8. **Documentation authority:** older docs contain stale synchronous API and
   workflow descriptions. Establish generated inventories or required update gates.
9. **Release management:** lifecycle scripts deliberately avoid builds and pulls;
   define versioned image promotion, rollback, and configuration drift detection.
10. **Trusting model output:** preserve evidence-based completion checks and avoid
    treating model narration or HTTP success as proof of host changes.
11. **Platform cutover routing:** `agent_v1` now carries the host/browser MAF
   contract through Hatchet for configured operators. Before exposing it to
   more users, complete stale-worker fencing tests for non-idempotent external
   effects and decide whether operator-only routing remains the intended policy.

## Assessment rubric

Score each dimension from 1 to 5 and cite repository evidence. A score without
evidence is not comparable.

| Dimension | 1 | 3 | 5 |
| --- | --- | --- | --- |
| Boundary clarity | Responsibilities and trust cross implicitly | Main ownership is visible but exceptions exist | Ownership, contracts, and trust transitions are explicit and enforced |
| Security and least privilege | Broad unauthenticated or host-equivalent access | Controls exist but rely on network placement or application policy | Layered authn/authz, narrow capabilities, auditable policy, minimized host access |
| Reliability and recovery | Failures lose state or repeat unknown side effects | Checkpoints and retries exist with manual recovery gaps | Defined idempotency, re-adoption, rollback/compensation, tested failure recovery |
| Data ownership and lifecycle | Stores and retention are ambiguous | Owners exist but backup/migration coupling remains | Clear ownership, schemas, retention, backup/restore, and migration contracts |
| Operability | Manual knowledge is required | Health, logs, and scripts cover common paths | Versioned deploys, rollback, SLOs, alerts, runbooks, and drift detection |
| Observability | Logs are isolated and hard to correlate | Shared IDs and diagnostics cover major paths | End-to-end traces, metrics, cost/latency attribution, durable audit trail |
| Evolvability | Changes require coordinated edits across hidden contracts | Services are modular but configuration coupling persists | Stable contracts, compatibility policy, contract tests, replaceable components |
| Performance and efficiency | Unbounded work or avoidable serial hops dominate | Work is bounded but overhead is weakly measured | Budgets, backpressure, concurrency controls, measured latency/cost tradeoffs |
| Testability | Mostly manual end-to-end validation | Unit and service tests exist with selected synthetic probes | Contract, failure-injection, security, recovery, and end-to-end tests are automated |
| Complexity proportionality | Components exceed the problem's demonstrated needs | Most components have a rationale with some duplication | Every boundary buys measurable isolation, scale, ownership, or replaceability |

## Constraints for proposed alternatives

Any alternative architecture must preserve or explicitly replace:

- local and remote model routing through an OpenAI-compatible interface;
- authenticated chat and durable conversation history;
- long-running, bounded, observable host and browser work;
- controlled access to `/opt` and selected Docker operations;
- durable session checkpoints and semantic memory;
- independent verification of completion and partial failure;
- Docker-only operation on one host today;
- compatibility with Traefik and existing model deployments;
- secret isolation from source, logs, prompts, and image layers.

Recommendations should distinguish immediate hardening, medium-term structural
work, and redesigns justified only by future scale or multi-tenant requirements.

## Source map

Start assessments with these files:

- `scripts/stack`
- `chatbot/compose.yaml`
- `chatbot/DEPLOYMENT.md`
- `chatbot/lib/ai/tools/delegate-agent-framework.ts`
- `agent-framework-service/docker-compose.yml`
- `agent-framework-service/docker-compose.vector.yml`
- `agent-framework-service/app.py`
- `agent-framework-service/pipeline.py`
- `agent-framework-service/task_runner.py`
- `agent-framework-service/session_service.py`
- `agent-framework-service/memory_service.py`
- `browser-mcp/docker-compose.yml`
- `browser-mcp/browser_mcp_server.py`
- `ubuntu_mcp_server/docker-compose.yml`
- `ubuntu_mcp_server/server/main.py`
- `ubuntu_mcp_server/server/policy.json`
- `litellm/docker-compose.yml`
- `litellm/config.yaml`
- `filebrowser/compose.yaml`
- `docs/dependencies.md`
- `docs/long-running-project-work.md`
- `docs/tool-chain-logging.md`
- `docs/agent-task-routing.md`

Do not treat `.github/improvements/redesign.md` as current-state evidence; it is
a historical implementation plan whose major phases have since been built.