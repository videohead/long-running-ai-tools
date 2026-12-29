# Agent API client contract (draft v0.1)

**Status:** implemented for the task API and OpenAI-compatible facade. It
defines how external chat-capable clients
(songbrain, audiobrain, videobrain via controlbrain, VSCode, later
WorldGraphStudio) consume Agent Framework capabilities over plain HTTP.

Parent decision: [new-architecture.md](new-architecture.md), "External callers
decision" (Option B extended).

## 1. Goals and non-goals

Goals:

- One HTTP contract, built once, reused by every client. No per-client MCP
  configuration, no "MCP inside Agent Framework" layering.
- Chat does more than return responses: a client becomes aware of project
  requirements (project profile, instruction files) and can hand deep work to
  Agent Framework while keeping fast local edits local.
- Zero disruption to existing clients: the chatbot path is unchanged, and
  songbrain's OpenAI-compatible connections keep working for users who connect
  their own model.

Non-goals:

- Not a replacement for the chatbot. The chatbot remains the primary product.
- Not a general MCP endpoint. The MCP bridge stays internal.
- Not a long-lived session bus. Clients poll or stream; there are no webhooks.

## 2. Transport and identity

- Base URL: `https://videohead.duckdns.org/agent-api-edge/v1` for remote
  clients. The service remains bound to loopback `127.0.0.1:8030`; Traefik
  provides TLS and strips `/agent-api-edge`. All requests and responses are
  JSON except streaming responses (SSE).
- Identity: static `AGENT_API_KEYS` values or the existing chatbot auth
  service (`auth-fastapi`, :8002). JWT clients obtain a token via
  `POST /api/login`. The edge rechecks the current user authorization row for
  every JWT, so revoked or deleted users are denied immediately. Tokens expire
  in 30 minutes by default, so every JWT client must handle 401/403 by
  re-authenticating or prompting the user.
- Every request carries a `caller` field (e.g. `songbrain`, `audiobrain`,
  `vscode`) used only for correlation logging and future rate limiting.

## 3. Endpoint set

The edge forwards to Agent Framework. The contract names the logical
operations; the edge may map them to existing MAF routes or thin wrappers.

| Operation | MAF route today | Purpose |
| --- | --- | --- |
| OpenAI compatibility | `POST /v1/chat/completions` | Native model inference or a durable task via `core-services-agent` |
| Model discovery | `GET /v1/models` | Advertise LiteLLM models plus `core-services-agent` |
| Submit task | `POST /tasks` (202) | Admit a durable task for a session |
| Session state | `GET /tasks/session/{session_id}` | Poll task status, result, pending input |
| Progress stream | `GET /runs/{session_id}/progress` (SSE) | Best-effort live progress |
| Resume | `POST /tasks/session/{session_id}/resume` | Supply user input to a paused task |
| Cancel | `POST /tasks/{task_id}/cancel` | Cancel an active task |
| Project discovery | `GET /project-profiles` | Let a client learn which project tags exist |

Session identity: the client owns `session_id` (one per chat/conversation).
Same-session continuation is how a client keeps conversational context across
task submissions.

The OpenAI adapter forwards requests for real LiteLLM model IDs unchanged apart
from internal identity attribution, allowing Open WebUI and Copilot BYOK to
retain their own tool loops. `core-services-agent` instead maps `messages` to a
bounded current request with nearby client history, derives or accepts a stable
session ID, and polls the durable task to a terminal state. Streaming requests
receive SSE framing; the final assistant content contains the task's
evidence-backed report. Static and JWT credentials are both enforced by the
same task-ownership check, including poll, resume, cancel, and progress calls.

## 4. Request shape

```json
{
  "message": "user text",
  "session_id": "songbrain-<uuid>",
  "caller": "songbrain",
  "model": "optional model override",
  "project_tag": "@audiobrain",
  "local_context": {
    "summary": "bounded text describing live project state",
    "selection": "currently selected node/record, if any"
  }
}
```

- `project_tag` is the identity hook: Agent Framework resolves the project
  profile (canonical path, instruction files, architecture, validation
  strategy) from the tag. Tags are authoritative; semantic memory is
  supporting context only. See [project-context-memory.md](project-context-memory.md).
- `local_context` is bounded and optional. It exists so a client can say
  "here is what the user is looking at right now" without the agent guessing.
  Clients must not send unbounded store dumps.

## 5. Response and event model

Submission returns 202 with task/session identifiers. The client then either
polls session state or consumes the SSE progress stream. Events must map onto
a minimal common set so every client UI can render them:

| Client event | Meaning |
| --- | --- |
| `delta` | Assistant text fragment |
| `step` | A plan step started/finished (name, status) |
| `tool_call` / `tool_result` | A tool invocation and its bounded outcome summary |
| `question` | Task paused; user input required (`pending_user_input`) |
| `done` | Terminal state: `verified`, `partial`, or `failed` |
| `error` | Transport or task error; does not imply server-side work stopped |

Terminal semantics follow the completion rules in
[new-architecture.md](new-architecture.md): `verified` only with sufficient
evidence, `partial` when work is incomplete, `failed` for terminal failure.

## 6. Client adapter pattern (songbrain as reference)

songbrain's chat panel depends only on `ChatAdapter`
(`src/agent/adapter.ts`):

```ts
interface ChatAdapter {
  send(history: ChatMessage[], onEvent: (e: AgentEvent) => void, signal?: AbortSignal): Promise<ChatMessage[]>;
}
```

The development arc is strictly additive:

1. **Keep** `createServerLoopAdapter` (the OpenAI-compatible server loop) as
   the default. Users who connect their own model — including a smaller,
   non-project-aware model — are unaffected. This is a product requirement,
   not a nicety.
2. **Add** `createAgentApiAdapter`: implements the same `ChatAdapter`
   interface. It authenticates against the auth service, submits to the Agent
   API with `project_tag: "@songbrain"` (or the appropriate tag), and maps
   Agent API events onto the existing `AgentEvent` union. Long-running task
   semantics (`question` → resume, `done` with `partial`) surface through the
   same event channel the panel already renders.
3. **Selection** is a user choice in the existing settings panel: "My LLM
   connection" (default, unchanged) vs "Agent Framework" (new). Settings gain
   an Agent API base URL and a login action; the OpenAI baseUrl/key/model
   fields keep their current meaning and fallback behavior.

The same pattern generalizes: controlbrain's shared `./agent/*` module hosts
the transport-agnostic loop shell and panel; each brain app supplies its local
tool executors and system prompt, and selects local-loop vs Agent API the same
way songbrain selects between adapters.

## 7. Local tools vs delegated work

Fast, local, UI-mutating edits (add node, set parameter, select, undo) stay in
the client's local loop — they mutate a live in-browser store and cannot move
server-side. Deep, project-aware work (multi-step implementation, research,
file/Docker/host effects, LangGraph workflows) delegates to the Agent API.
Clients decide the split; the contract only guarantees that delegated work
carries `project_tag` and bounded `local_context`.

For GitHub Copilot BYOK, configure the installed **OpenAI Compatible** model
provider with the edge's `/v1/chat/completions` URL, an
`Authorization: Bearer` value from its secure `apiKey` field, and a real model ID
from `GET /v1/models`. This preserves Copilot's native tool loop. Selecting the
virtual `core-services-agent` model instead delegates the request to the
server-side durable Agent Framework harness. The full JSON entry is maintained
in [`../agent-api-edge/README.md`](../agent-api-edge/README.md).

## 8. Client sequencing

1. **songbrain** (demo, serial): `createAgentApiAdapter` + settings selection.
2. **controlbrain** (parallel): shared `./agent/*` module lifted from
   audiobrain's loop; audiobrain adopts first; videobrain adopts after its
   web/control build is unblocked (prerequisite: ~197 strict `tsc` errors).
3. **VSCode** helper tool: same contract, pilot consumer.
4. **WorldGraphStudio** (later): tool-aware client consuming WGS abilities
   alongside Agent Framework work.