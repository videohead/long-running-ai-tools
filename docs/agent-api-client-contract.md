# Agent API client contract (draft v0.1)

**Status:** draft, informed by client research on 2026-12-13. Nothing in this
contract is deployed yet. It defines how external chat-capable clients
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

- Base URL: the Agent API edge (loopback in production; Traefik route later if
  public access is decided). All requests and responses are JSON except the
  progress stream (SSE).
- Identity: the existing chatbot auth service (`auth-fastapi`, :8002). Clients
  obtain a JWT via `POST /api/login` and send it as
  `Authorization: Bearer <token>`. Plain user logins; no per-client service
  accounts (the user base is small). Tokens expire in 30 minutes by default,
  so every client must handle 401 by re-authenticating or prompting the user.
- Every request carries a `caller` field (e.g. `songbrain`, `audiobrain`,
  `vscode`) used only for correlation logging and future rate limiting.

## 3. Endpoint set

The edge forwards to Agent Framework. The contract names the logical
operations; the edge may map them to existing MAF routes or thin wrappers.

| Operation | MAF route today | Purpose |
| --- | --- | --- |
| Submit task | `POST /tasks` (202) | Admit a durable task for a session |
| Session state | `GET /tasks/session/{session_id}` | Poll task status, result, pending input |
| Progress stream | `GET /runs/{session_id}/progress` (SSE) | Best-effort live progress |
| Resume | `POST /tasks/session/{session_id}/resume` | Supply user input to a paused task |
| Cancel | `POST /tasks/{task_id}/cancel` | Cancel an active task |
| Project discovery | `GET /project-profiles` | Let a client learn which project tags exist |

Session identity: the client owns `session_id` (one per chat/conversation).
Same-session continuation is how a client keeps conversational context across
task submissions.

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

## 8. Client sequencing

1. **songbrain** (demo, serial): `createAgentApiAdapter` + settings selection.
2. **controlbrain** (parallel): shared `./agent/*` module lifted from
   audiobrain's loop; audiobrain adopts first; videobrain adopts after its
   web/control build is unblocked (prerequisite: ~197 strict `tsc` errors).
3. **VSCode** helper tool: same contract, pilot consumer.
4. **WorldGraphStudio** (later): tool-aware client consuming WGS abilities
   alongside Agent Framework work.