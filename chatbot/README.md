# Chatbot

The chatbot is the authenticated user interface for the Core Services
long-running project-work platform. It is not a standalone chatbot template.
Its primary role is to keep each conversation's model, identity, progress,
history, and Agent Framework delegation together while a project task runs.

See the platform contract in
[`../docs/long-running-project-work.md`](../docs/long-running-project-work.md)
before changing chat routing or delegation behavior.

## Runtime responsibilities

- Authenticate users through the FastAPI auth service and the dedicated auth
  PostgreSQL database.
- Persist chat messages and chat-scoped model selection.
- Stream ordinary model responses through LiteLLM.
- Offer chatbot-local application tools for small operations.
- Delegate implementation, host, Docker, browser, diagnostics, research, and
  multi-step work to Agent Framework.
- Render durable progress and the final verified, partial, failed, or
  incomplete result in the normal assistant stream.

The chatbot does not execute host filesystem, shell, Docker, or browser MCP
tools directly. Those capabilities belong to Agent Framework and the MCP
services.

## Deployment

This service runs only in Docker. Start the integrated platform from the
repository root:

```bash
cd /opt/core-services
./scripts/stack start
./scripts/stack status
```

For a focused chatbot rebuild:

```bash
cd /opt/core-services/chatbot
docker compose build web
docker compose up -d --force-recreate web
```

The `web` service listens on `127.0.0.1:3000` with public access supplied by the
host's Traefik configuration. `auth-fastapi` listens on port `8002`, and
`auth-postgres` publishes loopback port `5434`.

Stop the project with:

```bash
cd /opt/core-services/chatbot
docker compose down
```

Do not run the production application directly on the host. Container image
configuration and entrypoint secret loading are part of the deployment
contract.

## Delegated project work

`delegateToAgentFramework` receives a self-contained project request and keeps
one execution promise per chat tool invocation. A configured platform operator
uses the Task Gateway/Hatchet path. Other users use the Agent Framework
`/tasks` request-reply path.

Both paths:

- carry the chat UUID as the session identity;
- forward the selected model;
- show checkpoint-derived progress;
- tolerate brief poll failures without assuming the task stopped;
- poll for up to 24 hours;
- distinguish verified completion from partial, failed, cancelled, and
  timed-out outcomes.

The implementation is in
[`lib/ai/tools/delegate-agent-framework.ts`](lib/ai/tools/delegate-agent-framework.ts).
That file is the source of truth for poll intervals, timeout limits, and
user-facing task-state handling.

> **Known architectural issue — read before touching this path.** The 24-hour
> poll budget above is *not* what a user actually experiences. Progress reaches
> the browser only as transient `data-waiting-status` parts on the single
> `/api/chat` response, and that route is capped at `maxDuration = 1860` (31
> minutes) in [`app/(chat)/api/chat/route.ts`](app/(chat)/api/chat/route.ts).
> For any task longer than ~31 minutes the live view goes dark while the harness
> keeps working correctly — the interface reads as "sleepy" precisely when the
> work is most substantial. **This is the main open issue.**
>
> Fixed 2026-12-12 (see the doc's D1–D4): concurrent delegations render as
> separate live cards (keyed by tool-call id) with a ticking elapsed counter
> and a "still working, no new output for Xm" hint. `/durable` requests are now
> fire-and-reply -- the response closes promptly and the final report is
> persisted to the chat when the task finishes -- and a browser-owned channel
> (`GET /api/tasks/progress`, polled by `use-durable-task-progress.ts` against
> an in-process registry) keeps the delegation card alive past the 31-minute
> response budget, across refreshes and navigation (single-replica scope). The
> one-blob final report (D5) is still open.
>
> Also shipped 2026-12-12: the card shows live run metrics (tool calls with
> per-tool counts and failures, model calls, tokens) mirrored from the
> harness's `tool_activity`; a failed step now stops the run fail-fast
> (`HARNESS_FAIL_FAST=0` restores continue-anyway); and running cards carry a
> "Stop task" button that cancels the durable task via
> `POST /api/tasks/cancel` (owner-only, proxied to the harness platform
> cancel).
>
> The diagnosis and the design decisions (progress decoupled from the chat
> stream, per-task identity, `maxDuration` vs 24h resolution, liveness
> heartbeats, streamed final reports) are in
> [`../docs/durable-progress-streaming.md`](../docs/durable-progress-streaming.md).
> Do not "fix" this by shortening poll intervals; that does not address any of
> the five structural causes.

Opening a new chat does not cancel a running task in another chat. A later turn
in the same chat can inspect the persisted session before continuing or
retrying. Timed-out or failed work may already have changed host files; the UI
must not claim otherwise or start a substitute task blindly.

## Model and service dependencies

LiteLLM provides the OpenAI-compatible chat endpoint at port `4200`. Agent
Framework is reached on port `8000` for delegated work. Runtime credentials are
supplied through host-managed Docker secrets and ignored `.env` files; they do
not belong in source or documentation.

Relevant configuration is in [`compose.yaml`](compose.yaml),
[`.env.example`](.env.example), and
[`deploy/production/README.md`](deploy/production/README.md).

## Operations

Check the full stack first:

```bash
cd /opt/core-services
./scripts/stack doctor
./scripts/stack trace RUN_ID
```

Inspect chatbot logs:

```bash
cd /opt/core-services/chatbot
docker compose logs -f web
tail -f logs/chatbot-current.log
grep 'agent_framework\|chat.post\|chat.stream' logs/chatbot-current.log
```

The production image is immutable and read-only. Rebuild the image after
source changes; restarting an existing image does not deploy them.

## Validation

Run supported tests through the root test utility:

```bash
cd /opt/core-services
./test-utilities/run chatbot-unit
./test-utilities/run chatbot-e2e
```

The end-to-end suite requires the live stack. Use `./scripts/stack doctor`
first.

For deployment detail, see [`DEPLOYMENT.md`](DEPLOYMENT.md) and
[`docs/operations.md`](docs/operations.md). For cross-service routing and
diagnostics, see
[`../docs/agent-task-routing.md`](../docs/agent-task-routing.md) and
[`../docs/tool-chain-logging.md`](../docs/tool-chain-logging.md).
