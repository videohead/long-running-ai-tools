# Core Services Monorepo

This repository contains the Docker-only services that make up the local agent
platform on one host. It is organized as independently deployable Compose
projects coordinated by [`scripts/stack`](scripts/stack).

## Projects

| Directory | Responsibility |
| --- | --- |
| `chatbot/` | Authenticated Next.js chat UI, application tools, and MAF delegation |
| `agent-framework-service/` | Microsoft Agent Framework planner, generator, evaluator, durable tasks, sessions, and memory APIs |
| `task-platform/` | Authenticated Task Gateway, Hatchet worker, typed workflows, and LangGraph checkpoints |
| `hatchet-control/` | Self-hosted Hatchet control plane and scoped token provisioning |
| `litellm/` | OpenAI-compatible model routing, usage, and spend accounting |
| `ubuntu_mcp_server/` | Policy-controlled host filesystem, command, and Docker MCP tools |
| `browser-mcp/` | Stateful browser automation MCP service |
| `filebrowser/` | Human file management for `/opt` |
| `test-utilities/` | Docker-only, service-pinned unit and integration test runners |
| `docs/` | Cross-service architecture, routing, logging, and dependency documentation |
| `scripts/` | Integrated stack lifecycle commands |

Start with:

- [`docs/agent-task-routing.md`](docs/agent-task-routing.md) for direct chat,
  MAF, Hatchet, and LangGraph routing;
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

## Lifecycle

```bash
./scripts/stack start
./scripts/stack status
./scripts/stack doctor
./scripts/stack projects
./scripts/stack trace RUN_ID
./scripts/stack memory-list USER_ID PROJECT_ID
./scripts/stack memory-purge USER_ID PROJECT_ID 30
./scripts/stack stop
```

`memory-purge` is a dry run unless the final argument is `apply`. Review the
returned provenance and content previews before deletion. See
[`docs/project-context-memory.md`](docs/project-context-memory.md).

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

## Publishing to GitHub

No remote is configured by default. After creating an empty GitHub repository:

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
