# Dependency graph, startup order, and service states

This document defines the operational dependency order for the services that
support long-running project chats. It is a startup and failure-domain
reference, not the user-facing execution contract.

This document maps every service the chatbot depends on, their port
assignments, network topology, correct startup order, and how to verify
health. It also documents the test-utilities shared test bed.

## Architecture

All services communicate over the **host loopback** (127.0.0.1). The
legacy `-network` Docker network has been dismantled. Services
that need to reach multiple host-published ports use
`network_mode: host`; services that only talk to same-project
peers use Docker service names.

## Dependency graph

```
Browser
  │
  ▼
Traefik (:443, host network)
  │
  ▼
chatbot-web-1 (:3000, host network)
  │
  ├──► LiteLLM (127.0.0.1:4200)
  │      ├──► litellm_db (db:5432, same compose project)
  │      └──► Provider APIs and configured model deployments
  │
  ├──► Agent Framework (127.0.0.1:8000, host network)
  │      │
  │      ├──► LiteLLM (127.0.0.1:4200, direct)
  │      │
  │      └──► Agent Framework MCP (127.0.0.1:8642, host network)
  │
  ├──► Postgres (127.0.0.1:5433, chatbot DB)
  │
  └──► Auth Postgres (127.0.0.1:5434, auth DB)
         │
         ├──► auth-fastapi (127.0.0.1:8002)
         │
         └──► filebrowser (127.0.0.1:8090, host network)
```

## Service inventory

| Service | Image / Build | Container port | Host port | Network | Compose file |
| --- | --- | --- | --- | --- | --- |
| chatbot-web-1 | `chatbot-web` (build) | 3000 | :3000 | host | `/opt/core-services/chatbot/compose.yaml` |
| litellm | `ghcr.io/berriai/litellm:v1.106.2` | 4000 | 127.0.0.1:4200 | litellm_default | `/opt/core-services/litellm/docker-compose.yml` |
| litellm_db | `postgres:16` | 5432 | 127.0.0.1:5433 | litellm_default | `/opt/core-services/litellm/docker-compose.yml` |
| agent-framework | `agent-framework-service` (build) | 8000 | 127.0.0.1:8000 | host | `/opt/core-services/agent-framework-service/docker-compose.yml` |
| agent-framework-mcp | `agent-framework-service` (build) | 8642 | 127.0.0.1:8642 | host | `/opt/core-services/agent-framework-service/docker-compose.yml` |
| agent-framework-session-store | `agent-framework-service` (build) | 8012 | 127.0.0.1:8012 | host | `/opt/core-services/agent-framework-service/docker-compose.yml` |
| agent-framework-memory | `agent-framework-service` (build) | 8003 | 127.0.0.1:8003 | host | `/opt/core-services/agent-framework-service/docker-compose.yml` |
| agent-vector-db | `pgvector/pgvector:pg16` | 5432 | 127.0.0.1:5435 | (own project) | `/opt/core-services/agent-framework-service/docker-compose.vector.yml` |
| browser-mcp | `browser-mcp` (build) | 8010 | 127.0.0.1:8010 | browser-mcp_default | `/opt/core-services/browser-mcp/docker-compose.yml` |
| ubuntu-mcp-server | `ubuntu-mcp-server` (build) | 8000 | 127.0.0.1:8001 | ubuntu-mcp-server_default | `/opt/core-services/ubuntu_mcp_server/docker-compose.yml` |
| traefik | `traefik:v2.11.31` | 80, 443 | 80, 443 | host | `/opt/traefik/docker-compose.yml` |
| chatbot-auth-db | `postgres:16` | 5432 | 127.0.0.1:5434 | chatbot_default | `/opt/core-services/chatbot/compose.yaml` |
| chatbot-auth-fastapi-1 | `auth-fastapi` (build) | 8002 | 127.0.0.1:8002 | chatbot_default | `/opt/core-services/chatbot/compose.yaml` |
| filebrowser | `local/filebrowser-pg:latest` | 8090 | 127.0.0.1:8090 | host | `/opt/core-services/filebrowser/compose.yaml` |

## Port assignments

| Host port | Service | Notes |
| --- | --- | --- |
| 3000 | chatbot-web-1 | |
| 4200 | litellm | |
| 5433 | litellm_db | Postgres (LiteLLM + chatbot) |
| 5434 | chatbot-auth-db | Postgres (auth: User, RefreshToken, ApiKey, etc.) |
| 5435 | agent-vector-db | pgvector (agent sessions + memory, db `agent_vectors`) |
| 8000 | agent-framework | |
| 8001 | ubuntu-mcp-server | Standalone MCP server |
| 8002 | auth-fastapi | FastAPI auth service (User, RefreshToken, ApiKey) |
| 8003 | agent-framework-memory | pgvector semantic memory + local embeddings |
| 8010 | browser-mcp | Headless-Chromium MCP mesh peer |
| 8012 | agent-framework-session-store | Durable session API |
| 8090 | filebrowser | File browser with postgres auth |
| 8642 | agent-framework-mcp | |
| 80/443 | traefik | |

No port conflicts remain.

The chatbot `/health` model-activity section uses LiteLLM&apos;s native
`/spend/logs/v2` API with the `chatbot` virtual key. That key is restricted to
`llm_api_routes` and `/spend/logs/v2`. The active Vivswan VS Code extension key
(`vscode-videohead-20261121`) has an empty `allowed_routes` list, which this
LiteLLM release treats as unrestricted; its own dashboard can therefore query
usage/cost endpoints directly. No separate usage database or sidecar owns these
metrics.

## Startup order

The whole stack is managed by one script, which starts projects in dependency
order and works from any directory (it pins each project with `-p <project> -f
<file>`):

```bash
bash /opt/core-services/scripts/stack start     # full stack, ordered
bash /opt/core-services/scripts/stack status    # ps across all projects
bash /opt/core-services/scripts/stack stop      # stop all (containers persist)
bash /opt/core-services/scripts/stack down      # remove all + orphans, keep volumes
```

For a single project the order below is what the script enforces. There is no
shared Docker network to create — each compose project is independent.

### Step 1: Start LiteLLM + Postgres

```bash
cd /opt/core-services/litellm
docker compose up -d
```

This starts `litellm_db` (Postgres) and `litellm`. They are on the
same compose project network and communicate via the service name
`db:5432`.

Wait for both to be healthy:

```bash
docker ps --filter name=litellm --format "table {{.Names}}\t{{.Status}}"
# Expected: both "Up ... (healthy)"
```

### Step 2: Start Agent Framework

```bash
cd /opt/core-services/agent-framework-service
docker compose up -d
```

Both `agent-framework` and `agent-framework-mcp` use
`network_mode: host`; Agent Framework reaches LiteLLM directly at
`127.0.0.1:4200`.

### Step 3: Start Auth Postgres + Auth Service

```bash
cd /opt/core-services/chatbot
docker compose up -d auth-postgres auth-fastapi
```

`chatbot-auth-db` (Postgres) holds the auth schema (User,
RefreshToken, ApiKey, etc.) on `127.0.0.1:5434`. `auth-fastapi`
(FastAPI) runs on `127.0.0.1:8002` and proxies auth operations.

### Step 4: Start Chatbot

```bash
cd /opt/core-services/chatbot
docker compose up -d web
```

The chatbot uses `network_mode: host` and reaches:
- LiteLLM at `127.0.0.1:4200`
- Agent Framework at `127.0.0.1:8000`
- Postgres at `127.0.0.1:5433`
- Auth Postgres at `127.0.0.1:5434`

### Step 5: Start Filebrowser (optional)

```bash
cd /opt/core-services/filebrowser
docker compose up -d
```

Filebrowser uses `network_mode: host` and reaches the auth Postgres
at `127.0.0.1:5434` for user authentication.

### Step 6: Start Ubuntu MCP Server (optional)

```bash
cd /opt/core-services/ubuntu_mcp_server
docker compose up -d
```

This is a standalone MCP server on its own Docker network. It does
not need to reach other services by name.

### Step 7: Start Traefik

```bash
cd /opt/traefik
docker compose up -d
```

Traefik uses `network_mode: host` and routes to all services via
their `127.0.0.1` addresses.

## Health check procedures

### Quick status

```bash
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}" | \
  grep -E "chatbot|litellm|agent-framework|ubuntu-mcp|traefik"
```

### Per-service health

| Service | Check | Expected |
| --- | --- | --- |
| chatbot | `curl -fsS http://127.0.0.1:3000/api/auth/session` | `{"url":...,"session":null,...}` |
| LiteLLM | `curl -fsS http://127.0.0.1:4200/health/liveliness` | `{"healthy":true,...}` |
| Agent Framework | `curl -fsS http://127.0.0.1:8000/ready` | `{"status":"ready",...}` |
| Agent Framework MCP | `curl -fsS http://127.0.0.1:8642/health` | `{"status":"ok"}` |
| Session store | `curl -fsS http://127.0.0.1:8012/health` | `{"status":"ok","service":"session-store",...}` |
| Memory service | `curl -fsS http://127.0.0.1:8003/health` | `{"status":"ok","service":"agent-memory",...}` |
| Browser MCP | `curl -fsS http://127.0.0.1:8010/health` | `{"status":"ok","service":"browser-mcp"}` |
| Vector DB | `docker exec agent-vector-db pg_isready -U agent_vector_app` | `accepting connections` |
| Ubuntu MCP | `curl -fsS http://127.0.0.1:8001/mcp` | `406` (MCP endpoint, no health route) |
| Traefik | `curl -fsS -o /dev/null -w '%{http_code}' https://videohead.duckdns.org/` | `301` or `200` |

### Docker health check status

```bash
for svc in chatbot-web-1 litellm-litellm-1 litellm-db-1 agent-framework agent-framework-mcp agent-framework-session-store agent-framework-memory agent-vector-db browser-mcp ubuntu-mcp-server; do
  status=$(docker inspect "$svc" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}no-healthcheck{{end}}' 2>/dev/null)
  echo "$svc: $status"
done
```

## End-to-end chat logging

Every user chat is logged at multiple points. The full trace for one
message:

1. **Chatbot** (`/opt/core-services/chatbot/logs/chatbot-YYYY-MM-DD.log`):
   - `chat.post.start` — request accepted
   - `chat.post.model_ready` — model resolved
   - `chat.litellm.request` — outbound to LiteLLM
   - `chat.tool.call` — per tool call
   - `chat.stream.end` — model stream finished
   - `chat.response.persisted` — messages saved to Postgres

2. **LiteLLM** (`docker logs litellm-litellm-1`):
   - Request status codes, model routing decisions
   - `LiteLLM_SpendLogs` row in Postgres (durable)

3. **Agent Framework** (`docker logs agent-framework`):
   - platform/task admission, planner/generator/evaluator, memory query, and step events
   - Durable sessions are stored in Postgres (`agent_sessions`, db `agent_vectors`
     on `127.0.0.1:5435`) via the session-store service; the
     `/opt/core-services/agent-framework-service/data/sessions` directory holds
     legacy pre-session-store JSON exports only.
   - Semantic records are stored in `agent_memories`; resolved project profiles,
     working context, and memory selection events remain in task JSONB.

4. **Postgres** (chat storage):
   - `Chat` table: one row per conversation
   - `Message_v2` table: one row per message (user + assistant)
   - `LiteLLM_SpendLogs`: one row per model request

### Querying chat history

```bash
# List recent chats
docker exec litellm-db-1 psql -U chatbot_app -d chatbot -c \
  "SELECT id, title, \"createdAt\" FROM \"Chat\" ORDER BY \"createdAt\" DESC LIMIT 10"

# Get messages for a specific chat
docker exec litellm-db-1 psql -U chatbot_app -d chatbot -c \
  "SELECT \"role\", \"createdAt\", \"parts\"->>'text' as text FROM \"Message_v2\" WHERE \"chatId\" = '<chat-id>' ORDER BY \"createdAt\""

# Recent LiteLLM requests
docker exec litellm-db-1 psql -U llmproxy -d litellm -c \
  "SELECT request_id, model, status, request_duration_ms, created_at
   FROM \"LiteLLM_SpendLogs\" ORDER BY created_at DESC LIMIT 20"
```

## Persistent chat storage

Chat sessions are stored in PostgreSQL (`litellm-db-1` container,
`chatbot` database, `chatbot_app` user). The schema is managed by
Drizzle ORM:

- **`Chat`** table: `id`, `title`, `userId`, `visibility`, `createdAt`
- **`Message_v2`** table: `id`, `chatId`, `role`, `parts` (JSON), `attachments` (JSON), `createdAt`
- **`User`** table: `id`, `email`, `name`, `isAnonymous`, `isAuthorized`

Migrations run at build time (`pnpm build` runs `tsx lib/db/migrate`)
and can be run manually:

```bash
cd /opt/core-services/chatbot
docker compose exec web npx tsx lib/db/migrate.ts
```

The database volume is owned by the `litellm-db-1` container and
persists across container restarts. The chatbot does not create or
destroy this database.

## Error recovery

### Chatbot unhealthy

```bash
# Check logs
docker logs --since=10m chatbot-web-1

# Common causes:
# - LiteLLM down: check litellm health
# - Postgres down: check litellm-db-1 health
# - Agent Framework down: check agent-framework health

# Restart
cd /opt/core-services/chatbot
docker compose restart web
```

### LiteLLM unhealthy

```bash
docker logs --since=10m litellm-litellm-1
docker logs --since=10m litellm-db-1

# Restart
cd /opt/core-services/litellm
docker compose restart
```

### Agent Framework unhealthy

```bash
docker logs --since=10m agent-framework
docker logs --since=10m agent-framework-mcp

# Check if LiteLLM is reachable from agent-framework
docker exec agent-framework curl -fsS http://127.0.0.1:4200/health/liveliness

# Restart
cd /opt/core-services/agent-framework-service
docker compose restart
```

### Ubuntu MCP Server stopped

```bash
# Check logs
docker logs --since=10m ubuntu-mcp-server

# Restart
cd /opt/core-services/ubuntu_mcp_server
docker compose up -d
```

### Full stack restart / teardown

Use the stack script — it runs every project pinned with `-p <project> -f
<file>`, so it works from any directory (a bare `docker compose ...` from a
directory without its compose file fails with "no configuration file provided"):

```bash
bash /opt/core-services/scripts/stack restart   # stop all (ordered), then start
bash /opt/core-services/scripts/stack down      # remove all + orphans, keep volumes
bash /opt/core-services/scripts/stack status    # verify
```

`down` removes containers and orphan/leftover one-shot containers (such as
`agent-framework-service-agent-framework-run-*` left behind by `docker compose
run`) without `-v`, so the embedding-model cache and Postgres volumes survive.
The MCP bearer key is an ignored host file rather than a Docker volume. The
command never touches the separate `agent-vector-db` project's data beyond
stopping/removing its container — that DB has its own Compose project.

Single-project teardown, if you only want to reset the harness:

```bash
cd /opt/core-services/agent-framework-service
docker compose down --remove-orphans
```

## Test-utilities shared test bed

`/opt/dev-projects/test-utilities` provides a Docker image (`test-utilities:latest`)
with Python 3.12, pytest, Playwright, Node.js, and pnpm. It is the shared
test environment for all `/opt` projects.

### Running chatbot tests via test-utilities

```bash
# Unit tests (no browser needed)
docker run --rm \
  -v /opt/core-services/chatbot:/opt/core-services/chatbot:ro \
  -w /opt/core-services/chatbot \
  test-utilities:latest \
  pnpm exec tsx --test tests/unit/*.test.ts

# E2E tests (requires chatbot running on localhost:3000)
docker run --rm \
  -v /opt/core-services/chatbot:/opt/core-services/chatbot \
  -w /opt/core-services/chatbot \
  -v playwright-browsers:/playwright-browsers \
  -e PLAYWRIGHT_BROWSERS_PATH=/playwright-browsers \
  -e PLAYWRIGHT=True \
  test-utilities:latest \
  pnpm exec playwright test
```

### Known test issue: mcp-tool-routing.test.ts

The `tests/e2e/mcp-tool-routing.test.ts` file is a **Jest test with
complete mocks**. It does NOT test real MCP routing. It:

- Mocks `mcpGatewayStubExecute` to return success for any
  `agent-framework-mcp__*` tool name
- Mocks `mockAgentFrameworkCall` to return canned responses
- Only verifies that tool names use the correct `__` namespace prefix
- Reads `route.ts` to check no `_router-ubuntu-controller` references

This test passes regardless of whether the real services are running.
It is a **naming convention test**, not an integration test.

The real E2E tests are in `tests/e2e/chat.test.ts` (Playwright), which
require the chatbot to be running and a model provider to be available.

### Test commands (from chatbot package.json)

| Command | What it does |
| --- | --- |
| `pnpm test:unit` | Run unit tests via `tsx --test` |
| `pnpm test` | Run Playwright E2E tests (requires running server) |
| `pnpm build` | Run DB migrations + `next build` |
| `pnpm db:migrate` | Run DB migrations only |

## Traefik routing

Traefik routes `videohead.duckdns.org` to services via
`/opt/traefik/dynamic.yml`. Relevant routes:

| Path prefix | Backend | Port |
| --- | --- | --- |
| `/` (root) | chatbot | `127.0.0.1:3000` |
| `/agent-framework` | agent-framework | `127.0.0.1:8000` |
| `/agent-framework-mcp` | agent-framework-mcp | `127.0.0.1:8642` |
| `/agent-api-edge` | agent-api-edge | `127.0.0.1:8030` |
| `/litellm` | litellm | `127.0.0.1:4200` |

There is **no route** for `ubuntu-mcp-server` in the
current `dynamic.yml`.
The Agent Framework and vLLM routes are exposed without device authentication.

## Credentials and secrets

| Secret | Location | Used by |
| --- | --- | --- |
| Auth secret | `/etc/chatbot/secrets/auth-secret` | chatbot (NextAuth) |
| Postgres password | `/etc/chatbot/secrets/postgres-password` | chatbot (DB access) |
| LiteLLM client key | `/etc/chatbot/secrets/litellm-client.key` | chatbot (LiteLLM API) |
| LiteLLM master key | `litellm` container env | LiteLLM admin |
| LiteLLM DB password | `litellm_db` container env | LiteLLM + chatbot |

## Current service states (as of 2026-11-09)

| Service | Status | Notes |
| --- | --- | --- |
| chatbot-web-1 | Up (healthy) | host network |
| litellm-litellm-1 | Up (healthy) | |
| litellm-db-1 | Up (healthy) | |
| agent-framework | Up (healthy) | host network |
| agent-framework-mcp | Up (healthy) | host network |
| ubuntu-mcp-server | Up (healthy) | port 8001 |
| traefik | Up | host network |

These are historical status notes from 2026-11-09. Current container state
must be checked from the host that runs Docker. No shared Docker network is
required.
