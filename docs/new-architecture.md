# Agent Platform Architecture

This document describes the architecture that supports long-running chat
sessions for implementing project work. It separates the current deployment
from optional future access models. Current behavior is defined by Compose
manifests, lifecycle scripts, and service source.

The canonical user workflow is in
[long-running-project-work.md](long-running-project-work.md).

## Current design

```mermaid
flowchart LR
    User[User] --> Chat[Chat session UI]
    Chat --> Auth[Auth service]
    Chat --> LLM[LiteLLM]
    Chat --> AF[Agent Framework API]

    AF --> PL[Tool-free planner]
    AF --> GEN[Tool-enabled generator]
    AF --> EV[Tool-free evaluator]
    GEN --> UMCP[Ubuntu MCP]
    GEN --> BMCP[Browser MCP]
    AF --> Session[Session API]
    AF --> Memory[Memory API]
    Session --> Vector[(Agent pgvector)]
    Memory --> Vector

    AF -. configured operator .-> Gateway[Task Gateway]
    Gateway --> Hatchet[Hatchet control plane]
    Hatchet --> Worker[Typed Task Platform worker]
    Worker --> AF
    Worker --> Checkpoints[(LangGraph checkpoints)]
```

The responsibilities are intentionally separated:

| Layer | Responsibility | Not responsible for |
| --- | --- | --- |
| Chatbot | User identity, conversation, per-chat model selection, task progress, assistant presentation | Host filesystem, Docker, browser tools, queue admission |
| Agent Framework | Project profiles, planning, tool-enabled implementation, checkpoints, scoped memory, evaluation | Public identity or Hatchet run authority |
| Task Gateway | Service authentication, actor/subject authorization, idempotency, task mapping, audit and status projection | Agent reasoning |
| Hatchet | Queueing, worker assignment, attempts, recovery, cancellation, authoritative platform run state | Selecting or invoking project tools |
| Task Platform worker | Execute a typed `agent_v1`, `normalize_v1`, or `langgraph_v1` contract | User authentication or chat persistence |
| Ubuntu MCP | Policy-controlled host files, commands, packages, Docker, background jobs | Planning or deciding that a task is complete |
| Browser MCP | Stateful browser capability and artifacts | General project orchestration |
| LiteLLM | Model inventory, routing, provider credentials, spend/usage | Tool execution or task durability |

Within Agent Framework, the execution boundary is further separated into a
tool-free planner, a tool-enabled generator, and a tool-free evaluator. Durable
tasks run the generator once per checkpointed plan step. The synchronous
compatibility endpoints run the three stages as one bounded pipeline. See
[pipeline-stages.md](pipeline-stages.md).

## Session and durability model

Every chat has an independent identity and selected model. Delegation sends the
chat ID, run ID, user/subject information where applicable, and model into the
Agent Framework task contract.

There are two active execution paths:

1. **Agent Framework task path:** the chatbot submits to `POST /tasks` and polls
   the session projection. Plans, step progress, and working context are
   checkpointed in the Agent Framework session store. This path supports
   long-running work and same-session continuation, but Agent Framework remains
   the task supervisor.
2. **Platform task path:** for configured operators, Agent Framework submits an
   idempotent `agent_v1` task to Task Gateway. Hatchet owns queue and worker
   recovery, while the worker supervises an inner Agent Framework `/tasks` run.
   Gateway and Hatchet state survive the originating web request.

Durable state is not the same as exactly-once external execution. Filesystem,
Docker, browser, and API effects must still be designed for replay safety or
inspected after interruption before retry.

LangGraph is deliberately narrower. `agent_v1` uses Agent Framework step
checkpoints. An explicit typed `langgraph_v1` task, or an Agent Framework
`langgraph_submit` child, uses a registered graph and the PostgreSQL
checkpointer. It is not inserted automatically into every long task.

## Project context

The task runner resolves stable project profiles before planning. A tag such as
`@audiobrain` resolves the project ID, canonical path, instruction files,
architecture, runtime, and validation strategy. The profile is the identity
source; semantic memory is untrusted supporting context.

Task context, project scopes, and memory events are persisted in the session
JSON. Only evaluator-verified results may generate automatic task-summary
memories. See [project-context-memory.md](project-context-memory.md).

## Agent Framework endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Process liveness |
| `GET /ready` | Dependency-gated readiness |
| `GET /diagnostics` | Redacted dependency and recent-issue snapshot |
| `GET /workflows` | Workflow discovery |
| `POST /chat` | Synchronous compatibility path |
| `POST /route` | Synchronous compatibility classification and run |
| `POST /tasks` | Admit a durable Agent Framework task |
| `GET /tasks/session/{session_id}` | Project task state for polling |
| `POST /platform/tasks` | Admit an operator task through Gateway/Hatchet |
| `GET /platform/tasks/{session_id}` | Subject-scoped platform state |
| `GET /runs/{session_id}/progress` | Best-effort active-run progress |

The chatbot's normal long task path uses submit/poll, not a single multi-hour
`/chat` request. A poll failure does not change authoritative task state.

## Deployed persistence

| State | Owner and store |
| --- | --- |
| Chat history and model selection | Chatbot PostgreSQL database |
| User/auth state | Auth FastAPI and auth PostgreSQL |
| Model routing and spend | LiteLLM PostgreSQL |
| Agent sessions, plans, step checkpoints, working context | Session API and agent pgvector PostgreSQL |
| Semantic memory | Memory API and agent pgvector PostgreSQL |
| Platform ownership, idempotency, mapping, audit events | Task Gateway PostgreSQL |
| Queue/run/attempt state | Hatchet PostgreSQL |
| LangGraph checkpoints | Task Platform checkpoint PostgreSQL |
| Browser artifacts and storage state | Browser MCP bind-mounted data |
| Host changes | Host filesystem and Docker state |

## Deployment model

The repository is a set of independent Compose projects coordinated by
[`../scripts/stack`](../scripts/stack). Most application traffic uses loopback or
host networking. Images generally contain source, so restarting an unchanged
image does not deploy source edits.

Traefik and model-serving projects are external dependencies. The stack script
does not pull, build, or release them. Review public routing and upstream
authorization separately from the existence of a loopback endpoint.

## MCP capability and secret boundaries

Agent Framework mounts Ubuntu MCP and Browser MCP directly. LiteLLM only performs
inference; it does not proxy those MCP tools. The separate
`agent-framework-mcp` process exposes a narrow MCP bridge to selected external
MCP clients.

MCP consumers share a bearer key stored in
`agent-framework-service/.env.mcp-bridge`, generated by
`scripts/init-env.sh`, and mounted read-only. Rotate all consumers together by
regenerating that file and recreating the affected containers. Never document,
commit, or log the key value.

The Ubuntu MCP service mounts `/` read-write at `/host` and the Docker socket.
Container unprivilege does not neutralize that effective privilege. Policy
enforcement, path resolution, command controls, Docker protection, bearer
authentication, and audit completeness are host-security requirements.

## Completion and observability

The system must report:

- `verified` only when the evaluator has sufficient evidence;
- `partial` when work or evidence is incomplete;
- `failed` for terminal execution failure;
- transport or polling uncertainty without claiming server-side work stopped.

The user-facing result should include changed files/resources, commands run,
validation evidence, and remaining limitations. HTTP status, model prose, and
planner completion are insufficient on their own.

Every hop should retain shared correlation fields where available: chat ID,
session ID, run ID, task ID, subject/actor identity, Gateway task ID, Hatchet
IDs, and graph thread ID. Use [tool-chain-logging.md](tool-chain-logging.md) for
the concrete log path.

## Current risks and decisions

1. **External authorization:** loopback is placement, not tenant isolation.
   Public Agent Framework or MCP routes require independent authentication and
   authorization.
2. **Identity binding:** Task Gateway compares stored subjects on later access,
   but service tokens and asserted actor/subject headers require a trusted
   ingress.
3. **Effect fencing:** Agent Framework and Hatchet checkpoints do not prove
   exactly-once host effects. Mutating workflows need idempotency or fencing
   tokens.
4. **Browser isolation:** Browser storage and tabs are shared within the
   Browser MCP process and need concurrency/tenant review before wider access.
5. **Cutover policy:** platform routing is currently operator-gated; any wider
   cutover needs admission capacity, recovery tests, SLOs, and rollback
   rehearsal.
6. **Shared failure domains:** chatbot/LiteLLM databases and host services still
   share a single host and some infrastructure.

These are platform design boundaries, not reasons to turn every request into a
new service. New infrastructure should be tied to a demonstrated failure mode
or requirement.
## External callers decision (resolved 2026-12-13)

The previously open question (who may call Agent Framework and the MCP mesh
beyond the chatbot) is resolved: **Option B, extended.** Agent Framework stays
private, but a shared "Agent API" edge exposes the agentic capabilities to any
chat-capable client — chatbot today, VSCode via a helper tool or custom
extension, and applications such as controlbrain or WorldGraphStudio later —
with one integration built once instead of per-client MCP configuration.

Decisions:

1. **Plain HTTP, one contract.** External clients submit and poll Agent
   Framework task endpoints (or a thin edge facade over them). The MCP bridge
   is explicitly NOT the external surface; it stays an internal, selected-client
   bridge. No "MCP inside Agent Framework" layering.
2. **Reuse the chatbot auth layer.** The auth FastAPI service
   (`auth-fastapi`, :8002) is the identity source for external callers: same
   JWT (HS256) and the same validate-the-token pattern NextAuth already uses.
   The chatbot flow is unchanged; external callers obtain tokens from the same
   service using their existing user accounts. No per-client service accounts
   or client-credentials flow: the user base is small (a handful of accounts),
   so a real user login is sufficient identity. The only client-specific
   signal is a `caller` correlation field supplied by the client (e.g.
   `vscode`, `controlbrain`) for logging and later rate-limit decisions.
3. **VSCode is a chat client.** The VSCode experience (helper tool or custom
   extension) targets only the Agent API and requires no MCP or per-service
   configuration at the editor.
4. **Chatbot stays untouched.** The chatbot keeps its current delegation path;
   nothing in this decision changes chatbot code, routes, or deployment.

Known prerequisites before the edge serves real external traffic (from the
risks above):

- Independent authentication and authorization on Agent Framework routes;
  loopback placement is not tenant isolation.
- Trusted subject/actor identity binding into Task Gateway so actor
  authorization works for non-chat callers.
- Browser MCP shared tabs/storage require concurrency and tenant review before
  multi-client use; consider per-caller isolation or serialization.

Build order: (1) authenticated edge + caller identity in correlation logs,
(2) VSCode client as the pilot consumer, (3) additional applications reuse the
same contract with no extra platform configuration.