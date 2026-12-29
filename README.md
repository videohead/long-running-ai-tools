# Core Services: Long-Running Project-Work Sessions

This repository is a Docker-managed, single-host platform for using long-running
chat sessions to implement project work. A session can plan a change, edit host
projects through policy-controlled tools, run containerized validation, preserve
progress across turns, and report only work supported by execution evidence.

This is not a generic chatbot template. The chatbot, Open WebUI, and a direct
GitHub Copilot BYOK client are three supported harnesses over the same model
and durable-work plane. The chatbot retains its browser session flow; Agent API
Edge authenticates external OpenAI-compatible clients; LiteLLM supplies model
routing; Agent Framework owns durable project execution; the Task Gateway and
Hatchet supervise selected operator tasks; and Ubuntu/Browser MCP provide
execution capabilities.

Start with the end-to-end behavior in
[`docs/long-running-project-work.md`](docs/long-running-project-work.md), then
use the focused documents below for architecture and operations.

## Projects

| Directory | Responsibility |
| --- | --- |
| `chatbot/` | Authenticated Next.js chat sessions, project requests, progress UI, and Agent Framework delegation |
| `agent-framework-service/` | Planner, tool-enabled generator, evaluator, durable tasks, project profiles, sessions, and memory APIs |
| `agent-api-edge/` | Authenticated task and OpenAI-compatible API for Open WebUI, Copilot, and other external clients |
| `task-platform/` | Authenticated Task Gateway, Hatchet worker, typed workflows, and LangGraph checkpoints |
| `hatchet-control/` | Self-hosted Hatchet control plane and scoped token provisioning |
| `litellm/` | OpenAI-compatible model routing, usage, and spend accounting |
| `ubuntu_mcp_server/` | Policy-controlled host filesystem, command, and Docker MCP tools |
| `browser-mcp/` | Stateful browser automation MCP service |
| `filebrowser/` | Human file management for `/opt` |
| `test-utilities/` | Docker-only, service-pinned unit and integration test runners |
| `docs/` | Cross-service architecture, routing, logging, and dependency documentation |
| `scripts/` | Integrated stack lifecycle commands |

- [`docs/long-running-project-work.md`](docs/long-running-project-work.md) for
  the session intent, lifecycle, state model, and completion contract;
- [`docs/pipeline-stages.md`](docs/pipeline-stages.md) for the planner,
  generator, evaluator boundaries and step checkpoints;
- [`docs/agent-task-routing.md`](docs/agent-task-routing.md) for direct chat,
  Agent Framework, Hatchet, and LangGraph routing;
- [`docs/agent-api-client-contract.md`](docs/agent-api-client-contract.md) and
  [`agent-api-edge/README.md`](agent-api-edge/README.md) for Open WebUI and
  GitHub Copilot BYOK configuration, bearer authentication, and the
  `core-services-agent` delegation model;
- [`docs/structured-task-cookbook.md`](docs/structured-task-cookbook.md) for
  project tags, structured durable requests, LangGraph JSON, and authoring;
- [`.github/architecture-summary.md`](.github/architecture-summary.md) for the
  current architecture baseline;
- [`docs/tool-chain-logging.md`](docs/tool-chain-logging.md) for trace and log
  correlation;
- [`docs/project-context-memory.md`](docs/project-context-memory.md) for project
  profiles, durable context, scoped memory, purge controls, and memory tracing;
- [`docs/dependencies.md`](docs/dependencies.md) for startup order and service
  dependencies.

For the project-facing narrative — positioning, the persistent-project and
multi-pass execution story, and messaging guidance — see
[`docs/summary-and-marketing.md`](docs/summary-and-marketing.md). It is
marketing and architecture-synthesis material; the documents above remain the
authoritative description of implemented behavior.

## Working through a project chat

Use a project profile tag when the target is a configured project:

```text
/durable Update @audiobrain user documentation to match current source. Read
its instruction files, make the source changes, run its Docker validation, and
report changed files plus actual test results.
```

The session forwards its chat identity, selected model, and correlation IDs to
the task runner. The runner resolves the profile, assembles scoped context,
checkpoints each plan step, executes allowed tools, and evaluates the resulting
evidence. Long requests expose progress while they run and can be inspected or
continued after interruption.

Planning and verification remain tool-free. Only the generator can mutate the
host or browser, and the durable task runner invokes it one plan step at a time.

An answer, HTTP 200, or process exit is not by itself proof of completed project
work. Inspect the final report for actual file changes and successful validation.
If a failed or timed-out task may already have changed the host, inspect the same
session and project before retrying.

## Supported harnesses

| Harness | Authentication | Model behavior |
| --- | --- | --- |
| `/chatbot` | Existing NextAuth browser session backed by the chatbot auth database | Uses LiteLLM directly and delegates durable work to Agent Framework |
| Open WebUI | Static bearer key from `agent-api-edge/.env`, or a chatbot JWT | Real model IDs retain Open WebUI's native loop; `core-services-agent` delegates to the durable Agent Framework harness |
| GitHub Copilot BYOK | Static bearer key in Copilot's secure OpenAI-compatible provider | Real model IDs retain Copilot's tool/agent loop; `core-services-agent` delegates to the durable server-side harness |

The external edge listens on loopback port `8030` by default and is a
Docker-managed service in the integrated stack. Its public bearer credentials
are separate from the internal LiteLLM client key, which is mounted read-only
and never returned to external clients. Traefik exposes the authenticated,
TLS-terminated endpoint at
`https://videohead.duckdns.org/agent-api-edge/v1`; the direct loopback port
remains local-only. Use the exact Copilot provider JSON in
[`agent-api-edge/README.md`](agent-api-edge/README.md).

Native model IDs are transparent LiteLLM requests and never enter Agent
Framework. A `litellm-vscode-chat.chat.timeout` error on a native model is not
a held Agent Framework session; compare the model directly against LiteLLM
before increasing the client timeout. Only `core-services-agent` creates a
durable task and waits for task state.

## Lifecycle

```bash
./scripts/stack start          # bring the full stack up (uses existing images)
./scripts/stack stop           # gracefully stop all services
./scripts/stack down           # full teardown: remove containers and orphans (preserves volumes)
./scripts/stack restart        # stop then start (reuses existing images)
./scripts/stack build          # rebuild all service images to integrate code changes
./scripts/stack rebuild        # down + build + start — full code-change cycle
./scripts/stack status         # show container status for every project
./scripts/stack doctor         # health-check all service endpoints
./scripts/stack projects       # list registered project profiles
./scripts/stack trace RUN_ID   # grep service logs for a specific run
./scripts/stack memory-list USER_ID PROJECT_ID
./scripts/stack memory-purge USER_ID PROJECT_ID [DAYS] [apply]
./scripts/prune                # report reclaimable Docker resources
./scripts/prune apply          # perform the removals
```

`restart` reuses existing images and is fast but will not pick up code changes.
Use `rebuild` when you need containers to reflect new code — it tears down the
stack, rebuilds every service image (chatbot, task-platform, agent-framework,
agent-api-edge, browser-mcp, ubuntu-mcp), and starts the stack fresh. `build`
can also be run standalone if you want to rebuild images without stopping or
starting anything.

The edge is included in `start`, `stop`, `restart`, `build`, `rebuild`, `down`,
`status`, and `doctor`. It starts after chatbot auth services and depends at
runtime on `:8002` for JWT validation, `:4200` for LiteLLM model access, and
`:8000` for durable Agent Framework tasks.

`memory-purge` is a dry run unless the final argument is `apply`. Review the
returned provenance and content previews before deletion. See
[`docs/project-context-memory.md`](docs/project-context-memory.md).

## Docker hygiene

Repeated `stack build` and `stack rebuild` cycles accumulate tagged images and
BuildKit cache indefinitely. [`scripts/prune`](scripts/prune) bounds that
growth. Like `memory-purge`, it is a dry run unless the final argument is
`apply`.

It removes non-running containers and unreferenced images past an age
threshold, and caps retained build cache. It never touches running containers
or volumes; unreferenced volumes are reported so Postgres data, the embedding
model cache, and secrets are never removed by accident.

Images that are expensive to rebuild or currently serve a live service are
protected by repository glob in
[`scripts/prune.protect`](scripts/prune.protect). Add a pattern there before
pruning if you introduce a new image that must survive. Thresholds are
overridable per run:

```bash
PRUNE_IMAGE_AGE_DAYS=30 PRUNE_BUILD_CACHE_KEEP=40GB ./scripts/prune apply
```

Tagged build artifacts are the main source of mess. Prefer rebuilding the
`:latest` tag that compose references and letting old layers age out, rather
than creating throwaway tags such as `:cutover-test` that nothing reclaims.

Each project also retains its focused Compose and control scripts for targeted
builds, tests, and maintenance.

## Repository policy

This is a source and configuration repository. Runtime data, credentials,
service tokens, local databases, logs, model caches, dependencies, and build
outputs are excluded by the root [`.gitignore`](.gitignore). Secret values must
remain in ignored `.env` or mounted secret files; commit only `.env.example`
templates.

The former nested Git repositories were intentionally flattened. Their prior
histories and remotes are not part of this monorepo.

Documentation under [`docs/`](docs) describes current contracts and operations.
Material under [`.github/improvements/`](.github/improvements) is proposal and
decision history. [`.github/architecture-summary.md`](.github/architecture-summary.md)
is a source-oriented baseline, but implementation and Compose manifests remain
the final authority.

## Publishing a fork to GitHub

This checkout already has a remote. For a new fork or relocated repository,
create an empty GitHub repository and configure its remote separately:

```bash
git remote add origin git@github.com:OWNER/REPOSITORY.git
git add --all
git status
git commit -m "Initialize core services monorepo"
git branch -M main
git push -u origin main
```

Review `git status` and the staged file list before the first commit, especially
when new service-local runtime directories or secret formats have been added.
