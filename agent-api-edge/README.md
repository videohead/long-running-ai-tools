# Agent API Edge

Authenticated HTTP facade in front of Agent Framework, exposing the
agentic capabilities to external chat-capable clients (songbrain,
audiobrain/videobrain via controlbrain, VSCode helper tool, later
WorldGraphStudio) as plain HTTP. One contract, built once, reused by every
client.

- Contract: [`../docs/agent-api-client-contract.md`](../docs/agent-api-client-contract.md)
- Decision: [`../docs/new-architecture.md`](../docs/new-architecture.md),
  "External callers decision" (Option B extended, resolved 2026-12-13)

## Design constraints

- Reuses the chatbot auth layer: callers present a JWT issued by
  `auth-fastapi` (:8002). Plain user logins; no per-client service accounts.
  Identity (`subject_id`, `chat_id`) is derived from the validated token and
  never accepted from the request body.
- The MCP bridge is explicitly NOT the external surface.
- Additive: the chatbot path is untouched. Loopback-only deployment; do not
  publish this port without independent auth review.
- Every request carries a `caller` tag (e.g. `songbrain`, `vscode`) used for
  correlation logging and forwarded to Agent Framework as
  `x-agent-api-caller`.

## Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Liveness (no auth) |
| `GET /project-profiles` | Discover project tags |
| `POST /tasks` | Submit a task (202); body: `message`, `caller`, optional `session_id`, `model`, `run_id`, `local_context` |
| `GET /tasks/session/{session_id}` | Poll session task state |
| `POST /tasks/session/{session_id}/resume` | Resume a paused task; body: `user_input`, `caller` |
| `POST /tasks/{task_id}/cancel` | Cancel an active task |
| `GET /runs/{session_id}/progress` | Poll live progress |

All endpoints except `/health` require `Authorization: Bearer <jwt>` obtained
from the auth service (`POST /api/login`). Tokens expire in 30 minutes by
default; clients must re-authenticate on 401.

`local_context` is a bounded (4000 char) description of the client's live
project state. It is appended to the message as a `<client_context>` block so
the agent sees what the user is working on. Project awareness comes from
project tags (`@audiobrain`, `@songbrain`, ...) in the message, which Agent
Framework resolves to project profiles.

## Run

```sh
docker compose up -d --build        # loopback :8030 (host networking)
```

Or via the stack script: `/opt/core-services/scripts/stack start` includes
this service (started after the auth services).

## Test

```sh
docker run --rm -v "$PWD":/app -w /app python:3.12-slim \
  sh -c "pip install -q -r requirements.txt pytest >/dev/null 2>&1; python -m pytest test_edge.py -q"
```

Tests stub the auth service and Agent Framework with `httpx.MockTransport`;
no live services are required.