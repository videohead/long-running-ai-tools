# Agent Platform Architecture

This document separates **what is running today** from **the target design**, so
it's clear what exists versus what still needs building.

## Target design (where we're headed)

```mermaid
graph TD
  UI[NextJS Frontend] --> GW[FastAPI Gateway — auth postgres]
  GW --> MAF[MAF harness — the brain<br/>Concierge / Planning / Coding / Research / Review workflows]
  GW --> LL[LiteLLM model broker]
  MAF --> LL
  MAF --> MESH[MCP Mesh]
  MESH --> FS[Filesystem]
  MESH --> DK[Docker]
  MESH --> BR[Browser]
  MESH --> GIT[Git]
  MESH --> DB[(Database)]
  LL --> NEM[Nemotron]
  LL --> QW[Qwen]
  LL --> FM[Future models]
```

The chatbot calls LiteLLM directly for model completions and delegates
multi-step work to the Agent Framework harness. The harness selects a workflow
internally and calls LiteLLM directly for inference; MCP tools remain in the
harness.

## Current state (what is actually running)

Chatbot and Agent Framework use the same LiteLLM model inventory directly.
Workflow classification remains in the Agent Framework `/route` endpoint.

| Component | Service / container | Endpoint | Status |
|---|---|---|---|
| Frontend (chat) | `chatbot-web-1` | :3000 | ✅ runs; thin — no host/MCP/media/workspace tools |
| FastAPI auth gateway | `chatbot-auth-fastapi-1` | :8002 | ✅ NextAuth → `/api/verify` |
| Auth postgres | `chatbot-auth-db` | 127.0.0.1:5434 | ✅ dedicated auth DB |
| **MAF harness (the brain)** | `agent-framework` | :8000 (`/chat`, `/route`, `/workflows`) | ✅ runs workflows + MCP tools |
| Session-store API | `agent-framework-session-store` | 127.0.0.1:8012 | ✅ running against the existing Postgres database |
| MAF MCP bridge | `agent-framework-mcp` | 127.0.0.1:8642 | ✅ bearer-authed bridge for external clients |
| Filesystem/system MCP | `ubuntu-mcp-server` | 127.0.0.1:8001 | ✅ (see auth note below) |
| Browser MCP | `browser-mcp` | 127.0.0.1:8010 | ✅ 18 tools, verified working |
| Vector DB | `agent-vector-db` | 127.0.0.1:5435 | ✅ pgvector 0.8.6 — local memory service active (384 dimensions) |
| LiteLLM (model broker) | `litellm-litellm-1` / `litellm-db-1` | :4200 / :5433 | ✅ separate model inventory |

### Durable context and project identity

The current chatbot delegation path uses `/platform/tasks` for configured
operators, Task Gateway/Hatchet supervision, and an idempotent inner MAF
`/tasks` run. The inner runner resolves deterministic project profiles before
planning, retrieves scoped pgvector memory before planning and each step, and
checkpoints structured working context in `agent_sessions` JSONB. Profiles own
stable project IDs, canonical roots, architecture, runtime, and validation
strategy; memory owns fresh reusable facts and verified expiring summaries.

See [agent-task-routing.md](agent-task-routing.md),
[project-context-memory.md](project-context-memory.md), and
[tool-chain-logging.md](tool-chain-logging.md).

### Model Mesh (today)

The local model inventory is exposed through LiteLLM alongside configured
remote providers. Agent memory uses its own local FastEmbed model, independent
of LiteLLM's chat and embedding inventory.

### MAF workflows (already implemented)

MAF exposes `POST /route`, which classifies a message into a workflow and runs
it — the caller never names a workflow. Keyword-based `_classify_workflow` maps
to: `concierge` (default), `planning`, `coding`, `research`, `review`. Each is a
specialised harness agent (`WORKFLOW_CONFIGS`) with its own prompt + loop budget.

### How a chat request flows today

1. NextJS frontend authenticates via the FastAPI gateway (auth postgres).
2. The chat route builds UI-native tools and `delegateToAgentFramework`.
3. Agentic/host work (filesystem, docker, browser, system) is delegated to the
   MAF harness, which mounts two MCP tools: the ubuntu controller + browser.
4. The harness runs the request against LiteLLM, executes MCP tools, and
   returns a status report.

## The open decision: who gets to call MAF and the MCP tools?

This is the central unresolved architectural choice, and it has wide
ramifications. The question is **which clients are allowed to invoke MAF and the
MCP mesh directly**, versus everything being funnelled through the chat UI.

### The capability surface being decided on

There are two distinct things a client might call:

1. **MAF as a reasoning/orchestration service** — the workflows (`concierge`,
   `planning`, `coding`, `research`, `review`) and the multi-step harness loop.
   Exposed over HTTP: `POST /route` (classify + run), `POST /chat` (run with an
   optional explicit `workflow`), `GET /workflows` (discovery), `GET
   /runs/{session_id}/progress` (live status of a long run), `GET /diagnostics`,
   `GET /health` + `/ready` (liveness). All of these are **synchronous** today:
   the request blocks for the entire run (up to `MAX_RUN_SECONDS`, ~8 min).
2. **The MCP mesh directly** — individual tools (filesystem, docker, browser,
   system). These are MCP servers speaking streamable HTTP + JSON-RPC, each
   gated by the shared `MCP_BRIDGE_API_KEY` bearer token (see below).

And there is a third, already-built bridge between them: **`agent-framework-mcp`**
(:8642) exposes MAF *itself* as MCP tools — `agent_chat`, `agent_diagnostics`,
`agent_new_session` — so any MCP-capable client can drive the harness as a tool
without knowing the HTTP API.

### The client-access options

**Option A — Chat-only (most restrictive).** Only the NextJS chatbot calls MAF
(via `delegateToAgentFramework`), and nothing calls the MCP mesh except MAF.
Copilot, scripts, and other tools get no direct access. *Pros:* single audited
entry point, simplest auth story, easy to reason about. *Cons:* Copilot Chat and
other tooling can't use the browser/filesystem tools directly; every agentic task
must go through a chat conversation; MAF's async/long-running nature is hidden
behind a chat request that can time out.

**Option B — MAF open to trusted clients, MCP mesh stays internal.** MAF's HTTP
API (`/route`, `/chat`, `/workflows`) is exposed to other first-party callers
(e.g. an orchestrator, a CLI, Copilot via an MCP adapter that wraps the HTTP
API), but the raw MCP tools stay reachable only by MAF. *Pros:* MAF stays the
single brain and the only thing that touches tools; other models/services can
submit work and poll; tool auth stays centralized. *Cons:* needs MAF to gain
async/streaming semantics to be pleasant for non-chat callers (today's calls
block for minutes); needs an auth boundary on MAF's HTTP API (currently loopback
only).

**Option C — MCP mesh open to trusted clients directly.** Copilot Chat, scripts,
and other MCP clients call `browser-mcp`, `ubuntu-mcp-server`, etc. directly with
the bearer key, *in addition to* MAF. *Pros:* most flexible — tools usable
without MAF's loop overhead; Copilot gets first-class tool use. *Cons:* auth is
now enforced per-server (and `ubuntu-mcp-server` currently doesn't enforce it);
you lose MAF's centralized orchestration/auditing for those calls; more surface
to secure.

**Option D — Hybrid (likely the realistic end state).** MAF open to trusted
callers (Option B) for orchestrated/multi-step work, *and* a curated subset of
read-mostly MCP tools exposed to Copilot Chat (Option C) for ad-hoc use — while
the powerful/mutating tools (docker control, filesystem writes, package installs)
stay MAF-only. This is the most granular but also the most to design and secure.

### Ramifications to weigh

- **Auth surface.** The MCP bridge requires its bearer key, but the
  Agent Framework HTTP API is exposed through Traefik without authentication.
  Restrict that route before exposing it beyond trusted network access.
- **Sync vs async.** Chat hides MAF's long runtimes behind a streaming chat
  response. Non-chat callers (an orchestrator, Copilot) need submit/poll or
  streaming — which MAF does not yet expose. This is the main *engineering* cost
  of opening MAF up.
- **Session/state ownership.** MAF persists task/session state as JSONB in
  `agent_sessions` through the session-store API and rejects concurrent runs on
  the same session (409). Semantic memory is separate in `agent_memories`.
  Multi-client access means deciding how sessions are named, shared, and cleaned
  up across callers.
- **Auditing.** Routing everything through MAF keeps one place that logs tool
  calls. Letting clients hit MCP tools directly bypasses that.
- **Copilot / external tools.** If the goal is "Copilot Chat and other tools can
  use these capabilities," the lowest-friction path is MCP: VS Code Copilot Chat
  is already an MCP client, so fronting the mesh (Option C) or MAF (via
  `agent-framework-mcp`, Option B) both plug straight in.

### Current lean (not yet decided)

No client-access decision has been made. Nothing yet exposes MAF beyond the
chatbot, and no external MCP client is configured to
use the mesh. The sections below (blockers, milestones, key rotation) apply
regardless of which option is chosen; the option only changes *who may call
what* and which endpoints need hardening.

## MAF HTTP API reference (as deployed today)

Base URL `http://127.0.0.1:8000` on the host. Traefik also exposes
`/agent-framework` publicly without authentication.
`/chat` and `/route` are synchronous compatibility endpoints. `/tasks` and
`/platform/tasks` are submit/poll durable APIs used by the active chatbot path.
State is keyed by session/task IDs and overlapping ownership is rejected or
idempotently re-adopted.

| Endpoint | Method | Body / params | Returns | Notes |
|---|---|---|---|---|
| `/health` | GET | — | liveness | used by the container healthcheck |
| `/ready` | GET | — | readiness | dependency-probe gated |
| `/diagnostics` | GET | — | operational snapshot | dependency health, MCP runtime, recent issues |
| `/workflows` | GET | — | workflow list | name, description, model_preference, loop budgets, default |
| `/route` | POST | `{message, session_id?, model?}` | `RouteResponse` | **classifies** the message into a workflow, then runs it. Caller never names a workflow |
| `/chat` | POST | `{message, session_id?, model?, workflow?}` | `ChatResponse` | runs the agent; pass `workflow` to force a specialist, omit for default |
| `/runs/{session_id}/progress` | GET | path: session_id | live progress | iteration, last tool/event, elapsed; 404 if no active run |

`RouteResponse` adds `workflow` (the classified name) to `ChatResponse`. Both
carry `response`, `session_id`, `model`, `status` (`completed`/`incomplete`),
`pending_tasks[]`, and `finish_reason`. An `incomplete` status means the run hit
its iteration/time budget with work outstanding — the response embeds a
structured status report rather than a partial answer; re-`POST /chat` with the
same `session_id` to resume it.

### MAF as an MCP tool

Independently of the HTTP API, `agent-framework-mcp` (loopback :8642, bearer
`MCP_BRIDGE_API_KEY`) exposes MAF itself over streamable-HTTP MCP as three tools
— `agent_chat`, `agent_diagnostics`, `agent_new_session` — so any MCP-capable
client (e.g. VS Code Copilot Chat) can drive the harness without this HTTP API.
This is the existing bridge relevant to Options B/C above.

## Blockers / decisions

- **Auth postgres rename** to `agent-state-db` (broader role) — pending, needs
  coordinated compose/config edits + sudo.
- ~~**ubuntu-mcp-server auth**~~ — resolved 2026-12-12. The server now loads the
  shared key via `MCP_BRIDGE_ENV_FILE` and enforces `BearerAuthMiddleware` on
  `/mcp`, failing closed when the key file is absent. `/health` and `/policy`
  stay public so `scripts/stack doctor` can probe liveness without the key.

## Completed milestones

1. ✅ FastAPI standalone auth service, running separately from the chatbot stack
2. ✅ Dedicated auth PostgreSQL (migrated off LiteLLM tables)
3. ✅ Chatbot NextAuth wired to FastAPI `/api/verify` (no direct DB access)
4. ✅ Browser MCP added to the MCP Mesh (`browser-mcp`, headless Chromium,
   loopback :8010), mounted directly on the MAF harness as a second MCP tool —
   not via LiteLLM, not in the chatbot. Verified end-to-end (navigate, text
   extraction, screenshot).
5. ✅ Chatbot stripped of direct host/MCP tool execution: `litellmMcpTools`, the
   `mcp-server.ts` JSON-RPC client, and `CHATBOT_ENABLE_DIRECT_MCP_TOOLS` removed
   from route.ts/compose. Chatbot now exposes only `delegateToAgentFramework` for
   agentic work. Chatbot = NextJS Frontend + FastAPI auth gateway + auth postgres.
6. ✅ Dormant media (image/video) and workspace subsystems removed from the
   chatbot and re-aligned to the upstream Vercel frontend. Deleted
   `generate-image.ts`, `generate-video.ts`, `workspace.ts`, `media-models.ts`,
   `media-settings.ts`, `media-storage.ts`, the `/api/media/*` routes, the
   `services/workspace/` service, `config/media-litellm.yaml`, and all wiring in
   the chat route / components / hooks / providers / schema. `delegateToAgentFramework`
   and all upstream tools (documents, suggestions, weather, files upload) kept.
7. ✅ Agent-framework session API runs on loopback :8012, separate from the
   auth gateway on :8002; local FastEmbed memory runs against pgvector with
   `BAAI/bge-small-en-v1.5`. Verified health, local inference, and live
   store/query/list/delete operations.

## MCP bridge key (shared secret)

The MCP mesh authenticates with a single bearer key, `MCP_BRIDGE_API_KEY`,
generated on the host by `agent-framework-service/scripts/init-env.sh`
(`openssl rand -hex 32`) and stored at
`agent-framework-service/.env.mcp-bridge` (mode 600). `scripts/stack start`
runs the script, which preserves any existing key so restarts never invalidate
configured MCP clients.

Every consumer bind-mounts that file read-only at `/run/secrets/mcp-bridge-env`
and reads it through `MCP_BRIDGE_ENV_FILE`: `agent-framework` (harness),
`agent-framework-mcp` (bridge), `browser-mcp`, and `ubuntu-mcp-server`. All
three MCP servers fail closed if the key is missing or malformed.

This replaced an earlier design that kept the key in a Docker volume
provisioned by a root one-shot container. The host file removes the privileged
container, removes a cross-project volume dependency, and makes the key
readable without entering a container.

### Why rotate
The previous key (prefix `d9f5339b78e…`) was hard-coded in `chatbot/compose.yaml` (now removed) and is therefore compromised. Rotate it.

### How to rotate (all consumers read the same file, so write once + restart)
```bash
cd /opt/core-services/agent-framework-service

# 1. Discard the current key and generate a fresh one.
rm -f .env.mcp-bridge
./scripts/init-env.sh

# 2. Restart every consumer so they reload the key:
docker restart agent-framework agent-framework-mcp browser-mcp ubuntu-mcp-server

# 3. Verify auth (initialize should return 200 with the key, 401 without):
KEY=$(sed -n 's/^MCP_BRIDGE_API_KEY=//p' .env.mcp-bridge)
for port in 8001 8010 8642; do
  curl -s -o /dev/null -w "$port auth=%{http_code}\n" \
    -X POST "http://127.0.0.1:$port/mcp" \
    -H "Authorization: Bearer $KEY" \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"rotate-check","version":"1"}}}'
done
```
Any MCP client that authenticates to these servers with the old key (e.g. VS Code Copilot Chat MCP config) must be updated to the new key.