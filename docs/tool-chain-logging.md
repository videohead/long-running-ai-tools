# Tool chain logging

The chatbot is a thin Next.js frontend. It executes no host or MCP tools
itself; it exposes UI-native AI SDK tools (create/edit/update-document,
request-suggestions, get-weather, file upload) plus a single delegation tool,
`delegateToAgentFramework`. All agentic and host work is delegated to the
agent-framework harness, which runs the multi-step loop and executes host
tools through the MCP mesh. This page is the map: where each log lives, which
event names mark each hop, and how to trace one delegated tool call end to
end.

## The chain

```
chatbot-web-1 :3000 (AI SDK UI tools + delegateToAgentFramework)
  -> agent-framework :8000 (harness "brain"; POST /chat or /route; multi-step loop)
    -> MCP mesh (streamable-HTTP + JSON-RPC, bearer MCP_BRIDGE_API_KEY):
         ubuntu-mcp-server 127.0.0.1:8001  (filesystem + system tools)
         browser-mcp       127.0.0.1:8010  (headless Chromium tools)
    -> LiteLLM litellm-litellm-1 :4200 (model broker)
      -> configured model deployment (local vLLM or remote provider)

Auth: chatbot NextAuth -> chatbot-auth-fastapi-1 :8002 -> chatbot-auth-db :5434
```

There is no LiteLLM server-side MCP gateway execution in the chatbot path,
no Metis Router, and no direct-MCP-tools mode in the chatbot. LiteLLM handles
model inference only; MCP execution happens in the harness.

Tool names are namespaced with a double underscore at the MCP boundary:
`server__tool` (for example `ubuntu-mcp-server__execute_command`). The
separator is `__`, not `:`. Hosted model APIs (OpenAI, Anthropic) reject
tool names that do not match `^[a-zA-Z0-9_-]+$`; the old colon form caused
every tool-bearing request to fail with
`Invalid 'tools[0].name': string does not match pattern`.

## Where the logs live

| Service | Location | Persistence |
| --- | --- | --- |
| chatbot | `/opt/core-services/chatbot/logs/chatbot-current.log` (symlink) plus dated `chatbot-YYYY-MM-DD.log` | Bind-mounted `./logs`; entrypoint tees stdout there |
| agent-framework | `docker logs agent-framework` | json-file driver, 10m x 3 rotation; durable sessions under `/opt/core-services/agent-framework-service/data/sessions` |
| browser-mcp | `docker logs browser-mcp` | json-file driver |
| ubuntu-mcp-server | `docker logs ubuntu-mcp-server` | json-file driver |
| LiteLLM | `docker logs litellm-litellm-1` | json-file driver |

Chatbot events use `event`, `level`, `service`, `timestamp`. The harness uses
the `message` field for the event name. Timestamps are UTC ISO-8601, so one
delegated call can be correlated across services by time window plus session
ID.

## Event dictionary

### chatbot (`service: "chatbot"`)

Emitted by `app/(chat)/api/chat/route.ts`, `lib/logger.ts`, and
`lib/ai/tools/delegate-agent-framework.ts`.

| Event | Level | Meaning |
| --- | --- | --- |
| `chat.post.start` | info | HTTP request accepted; chatId, selected models, message part count |
| `chat.post.model_ready` | info | Model resolved; `requestedModel`, `resolvedModel`, `supportsTools` |
| `chat.post.rejected` / `chat.post.bad_request` | warn | Request rejected before streaming (auth, validation) |
| `chat.litellm.request` | info | Outbound model request boundary; `chatId`, `messageCount`, `model`, `modelMessagesTokensHint` |
| `chat.memory.retrieved` / `.stored` | info | Memory read/write succeeded |
| `chat.memory.retrieve_failed` / `.store_failed` | warn | Memory read/write failed; non-fatal |
| `chat.tool.call` | info | A UI-native AI SDK tool call completed; `toolName`, truncated args/result, `toolCallId`, `chatId` |
| `chat.tool.mcp_error` | error | A tool call returned an error result |
| `chat.tool.mcp_error_loop` | error | Repeated tool errors in one turn; step guard tripped |
| `chat.stream.start` / `.chunk` / `.end` | info | Model stream lifecycle |
| `chat.stream.abort` | warn | Stream aborted (client disconnect or stop) |
| `chat.stream.error` | error | Model stream failed; `error.error.message` holds the upstream provider reason |
| `chat.stream.persistence_consumer_error` | error | Background SSE persistence consumer failed; the visible stream may still be fine |
| `chat.response.stream_started` | info | SSE handed to the browser |
| `chat.response.persisted` | info | Assistant messages saved to Postgres; `messageIds`, role summary |
| `chat.response.end` | info | UI message stream assembled; final message count |
| `chat.response.error` | error | Terminal wrapper shown in the UI as "An error occurred."; find the paired `chat.stream.error` for the cause |
| `chat.post.chatbot_error` / `chat.post.unhandled_error` | error | Request failed or crashed before streaming |
| `chat.title.fallback` | warn | Title generation failed (often the local model being down); fallback title kept |
| `agent_framework.delegate.start` | info | `delegateToAgentFramework` invoked; harness request sent |
| `agent_framework.delegate.result` | info/warn | Harness outcome: finish reason, pending-task count; incomplete results are warnings, not success |
| `agent_framework.delegate.error` | error | Harness request failed; upstream HTTP or transport error details |
| `agent_framework.delegate.duplicate` | warn | Repeated/parallel delegation in the same turn reused the existing execution; no new run |
| `agent_framework.delegate.busy` | warn | Harness returned HTTP 409 (session already has an active run); wait, do not retry |
| `agent_framework.delegate.busy_watch_done` | info | The active run observed after a 409 finished |

### agent-framework (`service: "agent-framework-service"`)

Emitted by the harness; the event name is in the `message` field.

| Event | Level | Meaning |
| --- | --- | --- |
| `agent runtime started` | info | Harness startup; logs MCP gateway URL, `connected`, and `loaded_tools` count |
| `agent run started` | info | A new harness run began for a delegated session |
| `agent tool call started` | info | A host tool call was dispatched through the MCP mesh; tool name and server included |
| `agent tool call finished` | info | The tool call completed; inspect the payload for tool-level errors even on transport success |
| `agent run already active` | warn | Overlapping run for the session rejected (surfaced to the chatbot as HTTP 409) |
| `model.resolved` | info | Model resolved for the run |
| `dependency issue` | warn | A dependency (MCP server, model) is degraded |
| `harness run exceeded alert threshold` | warn | Run is taking unusually long |

Run progress is queryable while a run is active via
`GET /runs/{session_id}/progress`.

## Failure signatures

| Symptom | Check before concluding |
| --- | --- |
| `AI_NoSuchToolError`, empty available-tools list | The resolved model's `supportsTools` is false or `activeTools` is empty. The chatbot only exposes UI tools plus `delegateToAgentFramework`; check `chat.post.model_ready` |
| HTTP 409 from the harness | That session already has an active run (`agent run already active` / `agent_framework.delegate.busy`). Wait for it; do not retry |
| HTTP 200 with `status: "incomplete"` | The run hit its iteration/time budget. Inspect `pending_tasks` and the embedded status report; do not claim success. Re-POST `/chat` with the same `session_id` to resume |
| 401 from an MCP server (browser-mcp :8010, agent-framework-mcp :8642) | Bearer key missing or stale. The MCP mesh shares `MCP_BRIDGE_API_KEY` from the `agent-framework-service_agent-framework-mcp-secrets` volume; check it is mounted and current |
| MCP `Session not found` | The streamable-HTTP session expired; the client must reinitialize |
| LiteLLM `BadRequestError` | Malformed request or unsupported parameter for the target model |
| LiteLLM `ContextWindowExceededError` | Prompt plus history exceeded the model's context window |
| LiteLLM `Connection error` | Usually a down model deployment; check the corresponding provider or vLLM service |

## Health/verification commands

```bash
curl -fsS http://127.0.0.1:8000/ready
curl -fsS http://127.0.0.1:8000/diagnostics
docker logs --since=10m chatbot-web-1 agent-framework browser-mcp ubuntu-mcp-server litellm-litellm-1
```

An HTTP 200, a readiness pass, or a non-zero loaded-tool count is not proof a
task completed. Never use model narration as evidence of host work. Validate
with a synthetic delegated request and inspect the actual tool result in the
saved harness session under
`/opt/core-services/agent-framework-service/data/sessions`.

## Correlating one delegated call end to end

**Preferred: grep by `run_id`.** Every delegated run carries a `run_id`
(UUIDv4) generated at the chatbot. See [Run ID tracing](#run-id-tracing)
for the full schema and grep commands.

**Step-by-step (pre-tracing or for detail):**

1. `chat.post.start` (chatbot) — request accepted; note the `chatId` and `runId`.
2. `chat.post.model_ready` (chatbot) — confirm `supportsTools` is true.
3. `chat.litellm.request` (chatbot) — model request dispatched.
4. `agent_framework.delegate.start` (chatbot) — the model chose
   `delegateToAgentFramework`; note the harness `session_id`.
5. `agent run started` (agent-framework) — harness accepted the run. If you
   see `agent_framework.delegate.busy` / HTTP 409 instead, another run owns
   the session; wait and watch for `agent_framework.delegate.busy_watch_done`.
6. `agent tool call started` -> `agent tool call finished` (agent-framework)
   — one pair per host tool call. For MCP-level detail, correlate by time in
   `docker logs browser-mcp` or `docker logs ubuntu-mcp-server`.
7. `agent_framework.delegate.result` (chatbot) — harness returned; a
   `status: "incomplete"` result means budget exhaustion, not success.
8. `chat.stream.end`, `chat.response.end`, `chat.response.persisted`
   (chatbot) — the assistant reply streamed and saved.

If the chain stalls, the failure lies between the last event that fired and
the next one that did not. For model-side failures between steps 3 and 4,
check `docker logs litellm-litellm-1` and the corresponding model provider.

## Run ID tracing

Every delegated run carries a `run_id` (UUIDv4) that originates at the
chatbot and propagates through the entire chain. This replaces the old
"time window plus session ID" correlation method with a single shared
identifier.

### Origin and flow

```
route.ts (POST /api/chat)
  runId = crypto.randomUUID()          <- origin
  -> createAgentFrameworkTool(..., { runId })
    -> callAgentFramework(..., runId)
      -> POST /chat { run_id: runId }  <- sent to harness
        -> app.py run_chat()
          -> trace_event(run_id, ...)  <- all trace events carry run_id
```

The `run_id` is a per-delegation identifier, distinct from the
conversation-level `chatId` (which is the `session_id`). One chat
conversation can produce multiple `run_id`s (one per delegation call).

### Trace event schema

The harness emits structured trace events via a dedicated `trace` logger.
Each event is a JSON line with these fields:

| Field | Type | Description |
|---|---|---|
| `run_id` | string | Client-generated trace ID (UUIDv4) |
| `session_id` | string | MAF session (chatbot `chatId`) |
| `event` | string | Event type (see below) |
| `timestamp` | string | ISO 8601 UTC |
| `model` | string | Resolved model ID |
| `step` | int | Iteration number (tool events) |
| `tool` | string | Tool name (tool events) |
| `args` | object | Validated tool arguments (tool_call_start) |
| `result` | object | Tool result (tool_call_finish) |
| `queue_ms` | float | Time from request receipt to model call start |
| `model_latency_ms` | float | Total model/streaming duration |
| `token_usage` | object | `{ input_tokens, output_tokens, total_tokens }` |
| `finish_reason` | string | `completed`, `max_iterations`, `timeout`, `error` |
| `checkpoint` | string | `session_id:iterN` — last completed iteration |
| `status` | string | `completed`, `incomplete`, `error` |

### Event types

| Event | Emitted at | Key fields |
|---|---|---|
| `run_start` | Request accepted, before model call | `model`, `workflow` |
| `tool_call_start` | Each tool invocation (per iteration) | `step`, `tool`, `args`, `checkpoint` |
| `tool_call_finish` | Each tool result received | `tool`, `result` |
| `run_finish` | Run completed (success or incomplete) | `status`, `finish_reason`, `duration_ms`, `queue_ms`, `model_latency_ms`, `token_usage`, `steps`, `checkpoint` |
| `run_timeout` | Run exceeded `HARNESS_RUN_TIMEOUT_S` | `model`, `elapsed_s` |
| `run_error` | Unhandled exception during run | `model`, `component`, `message` |

### Correlating across services

Given a `run_id`, grep all three services:

```bash
# Chatbot (route.ts + delegate-agent-framework.ts)
docker logs chatbot-web-1 2>&1 | grep "<run_id>"

# MAF harness (app.py trace events + structured logs)
docker logs agent-framework 2>&1 | grep "<run_id>"

# LiteLLM (by time window; LiteLLM does not receive run_id)
docker logs litellm-litellm-1 2>&1 | grep "<timestamp-window>"
```

The chatbot logs `runId` in `chat.post.start`, `chat.litellm.request`,
`chat.tool.call`, `chat.stream.end`, and `chat.response.end`. The harness
logs `run_id` in every trace event and in the structured `chat.request`,
`chat.response`, and `chat.error` events.

### Where trace events appear

- **Harness stdout**: `docker logs agent-framework` — trace events are
  emitted as JSON lines with `"logger": "trace"`.
- **Structured logs**: The `trace` logger writes to the same stdout as the
  main app logger, so all events appear in the same log stream.
- **Chatbot stdout**: `docker logs chatbot-web-1` — the `runId` field in
  JSON log lines from `route.ts` and `delegate-agent-framework.ts`.
