# Agent API Edge

Authenticated facade in front of Agent Framework. It exposes the task API and
an OpenAI-compatible endpoint for external chat clients such as Open WebUI or
an OpenAI-compatible GitHub Copilot Chat harness.

- Contract: [`../docs/agent-api-client-contract.md`](../docs/agent-api-client-contract.md)
- Decision: [`../docs/new-architecture.md`](../docs/new-architecture.md),
  "External callers decision" (Option B extended, resolved 2026-12-13)

## Design constraints

- Accepts either a static bearer key from `AGENT_API_KEYS` or a JWT issued by
  `auth-fastapi` (:8002). JWTs are checked against the current authorized user
  record, so deleted or de-authorized chatbot users stop working immediately.
  Identity (`subject_id`, `chat_id`) is derived from the validated credential
  and never accepted from an untrusted request body.
- The MCP bridge is explicitly NOT the external surface.
- Additive: the chatbot path is untouched. Binding is loopback-only by default.
  Set `AGENT_API_EDGE_HOST=0.0.0.0` only when firewall rules or a trusted
  reverse proxy protect port 8030.
- Every request carries a `caller` tag (e.g. `songbrain`, `vscode`) used for
  correlation logging and forwarded to Agent Framework as
  `x-agent-api-caller`.

## Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Liveness (no auth) |
| `GET /v1/models` | OpenAI-compatible discovery for LiteLLM models plus the `core-services-agent` virtual model |
| `POST /v1/chat/completions` | Native LiteLLM inference, or durable Agent Framework work when `core-services-agent` is selected |
| `GET /project-profiles` | Discover project tags |
| `POST /tasks` | Submit a task (202); body: `message`, `caller`, optional `session_id`, `model`, `run_id`, `local_context` |
| `GET /tasks/session/{session_id}` | Poll session task state |
| `POST /tasks/session/{session_id}/resume` | Resume a paused task; body: `user_input`, `caller` |
| `POST /tasks/{task_id}/cancel` | Cancel an active task |
| `GET /runs/{session_id}/progress` | Poll live progress |

All endpoints except `/health` require `Authorization: Bearer <credential>`.
The credential is either a static value in the comma-separated
`AGENT_API_KEYS` setting or a chatbot JWT obtained from `POST /api/login`.
JWTs expire in 30 minutes by default.

The edge's LiteLLM credential is an internal read-only secret. External
clients never receive or send it. Their bearer credential identifies the edge
subject and is attached to LiteLLM metadata for attribution. A LiteLLM master or
client key is not a valid external edge credential.

`local_context` is a bounded (4000 char) description of the client's live
project state. It is appended to the message as a `<client_context>` block so
the agent sees what the user is working on. Project awareness comes from
project tags (`@audiobrain`, `@songbrain`, ...) in the message, which Agent
Framework resolves to project profiles.

## Run

```sh
cp .env.example .env
# Set AGENT_API_KEYS, then:
docker compose up -d --build
```

Or via the stack script: `/opt/core-services/scripts/stack start` includes
this service after the auth services. The stack's `stop`, `down`, `build`,
`rebuild`, `restart`, `status`, and `doctor` commands also own this container
and image.

## /chatbot

The chatbot keeps its existing NextAuth/browser session path and does not route
through the edge. Its user identity comes from the same auth database. This
avoids changing the tested browser flow while giving external clients access to
the same model inventory and Agent Framework backend.

## Open WebUI

Configure an OpenAI connection with:

- Public API base URL: `https://videohead.duckdns.org/agent-api-edge/v1`
- Loopback alternative: `http://CORE_SERVICES_HOST:8030/v1`
- API key: one `AGENT_API_KEYS` value, or a current chatbot JWT
- Model: any model returned by `/v1/models`

For the common same-host Open WebUI container, use the host gateway address
instead of `127.0.0.1` inside the container. For a separate host, set
`AGENT_API_EDGE_HOST=0.0.0.0` and restrict port 8030 at the host firewall.

Select a real LiteLLM model for normal Open WebUI chat and local Open WebUI
behavior. Select `core-services-agent` when the request should run as a durable,
project-aware Agent Framework task. Agent tasks may remain open for several
minutes; streaming returns keepalive framing and the final evidence-backed
report.

To keep separate Open WebUI conversations from colliding, provide
`X-Agent-Session-Id`. If absent, the edge derives one from the authenticated
subject, requested model, and first user message. The task API also accepts an
explicit `session_id`.

## GitHub Copilot BYOK

Point the BYOK OpenAI-compatible provider at the same `/v1` base URL and use a
real model returned by `/v1/models` to retain Copilot's own tool/harness loop.
Use `core-services-agent` only when Copilot should delegate the whole request to
the server-side durable harness. The external API key is sent as
`Authorization: Bearer ...`.

In VS Code, open **Manage Models**, add an **OpenAI Compatible** provider, and
enter the key from `agent-api-edge/.env` in its secure API-key prompt. Add this
model entry:

```json
{
  "id": "local/spark-qwen4-35b-a3b-basalt",
  "name": "Core Services Qwen4",
  "url": "https://videohead.duckdns.org/agent-api-edge/v1/chat/completions",
  "toolCalling": true,
  "vision": false,
  "maxInputTokens": 491520,
  "maxOutputTokens": 32768,
  "streaming": true,
  "requestHeaders": {
    "X-Agent-Api-Caller": "github-copilot-byok"
  }
}
```

For a remote Copilot host, use
`https://videohead.duckdns.org/agent-api-edge/v1/chat/completions`; Traefik
terminates TLS and forwards the authenticated route to loopback port 8030.
Use `http://127.0.0.1:8030/v1/chat/completions` only when Copilot runs on the
same host. Opening port 8030 directly requires `AGENT_API_EDGE_HOST=0.0.0.0`
and an external firewall/reverse-proxy restriction. Do not put the bearer value in `requestHeaders`;
the OpenAI Compatible provider's secure `apiKey` field supplies the
`Authorization: Bearer` header.

The provider configuration as a whole is:

```json
{
  "apiKey": "<AGENT_API_KEYS value from agent-api-edge/.env>",
  "models": [
    {
      "id": "local/spark-qwen4-35b-a3b-basalt",
      "name": "Core Services Qwen4",
      "url": "https://videohead.duckdns.org/agent-api-edge/v1/chat/completions",
      "toolCalling": true,
      "vision": false,
      "maxInputTokens": 491520,
      "maxOutputTokens": 32768,
      "streaming": true,
      "requestHeaders": {
        "X-Agent-Api-Caller": "github-copilot-byok"
      }
    }
  ]
}
```

To delegate the full request to the server-side durable harness instead of
retaining Copilot's own tools, add another model with
`id: "core-services-agent"`, the same URL and bearer provider, lower token
limits such as 32768/8192, `toolCalling: false`, and `vision: false`. The native
model entry above is the recommended default for Copilot agent mode.

## Timeout diagnosis

Real model IDs are proxied directly to LiteLLM; they do not enter Agent
Framework and do not acquire a durable Agent Framework session. Only the
virtual `core-services-agent` ID takes the durable task path.

The LiteLLM VS Code extension applies
`litellm-vscode-chat.chat.timeout` (300000 ms by default) to its request. A
timeout with that exact message is therefore client-side cancellation of a
native-model request, not evidence that Agent Framework held the session open.
Check the edge log for `native model request` versus `task submitted`:

```text
native model request caller=... model=... auth_source=...
task submitted caller=... session=... auth_source=...
```

Before raising `chat.timeout`, probe the same model directly through LiteLLM or
through the edge. If it produces no response headers in 120-300 seconds there,
the deployment backend is stalled and increasing the VS Code timeout only keeps
the failing request alive. Select another advertised model (for example
`local/spark-qwen4-35b-a3b-basalt`) or repair the LiteLLM deployment route.
For healthy models with intentionally slow generation, raising the extension
timeout is appropriate; the edge's completion timeout must be at least as
large.

Recommended credential choices:

| Harness | Authentication |
| --- | --- |
| Chatbot browser | Existing NextAuth session; no edge key |
| Open WebUI server | Static edge key from `AGENT_API_KEYS` |
| GitHub Copilot BYOK | Static edge key from `AGENT_API_KEYS` |
| Interactive custom client | Chatbot JWT; refresh after 30 minutes |

## Test

```sh
docker run --rm -v "$PWD":/app -w /app python:3.12-slim \
  sh -c "pip install -q -r requirements.txt pytest >/dev/null 2>&1; python -m pytest test_edge.py -q"
```

Tests stub the auth service and Agent Framework with `httpx.MockTransport`;
no live services are required.