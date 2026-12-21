# Core Services Test Utilities

This Docker-only test project gives the independently deployed core services a
single test entry point without combining their runtime dependencies into one
large toolbox image.

Tests protect the platform's project-work contract: a long-running task must
preserve scoped state, reject invalid ownership and admission, recover through
the expected durability layer, and produce verifiable evidence rather than a
success-shaped model response.

Each suite uses the service's pinned dependency source:

| Suite | Environment |
| --- | --- |
| `task-platform` | Python 3.13 plus `requirements-dev.txt` and production requirements |
| `agent-framework` | The current `agent-framework-service:latest` image |
| `langgraph-e2e` | Live Agent Framework tool -> Gateway -> Hatchet -> LangGraph canary |
| `chatbot-unit` | The chatbot Dockerfile's Playwright `test-dependencies` stage |
| `chatbot-e2e` | The same pinned Playwright stage, using host networking |

Python and chatbot source is mounted read-only, so tests see current edits
without rebuilding dependency layers. Both chatbot suites share a dependency-only
image selected by a hash of the Dockerfile, package.json, pnpm-lock.yaml, and
.dockerignore. The runner builds only when that image is missing or an input
changes. Source-only edits skip Docker build entirely. Dependencies stay inside
the image; host node_modules, production .env files, and deployment secrets are
not mounted. New source directories or root-level runtime configuration files
must be added to the shared chatbot-source mounts in compose.yaml.

Test results, browser reports, and Next.js build output use disposable tmpfs
mounts. Continue using ./test-utilities/run for both chatbot suites; there is no
host pnpm installation or separate test workflow.

The Task Platform suite overlays `.env.hatchet` and `.env.local` with non-secret
local test values. Unit-test collection never reads deployment token files.

## Usage

```bash
cd /opt/core-services

./test-utilities/run list
./test-utilities/run task-platform
./test-utilities/run agent-framework
./test-utilities/run langgraph-e2e
./test-utilities/run chatbot-unit
./test-utilities/run all
```

Pass native test selectors after a suite name:

```bash
./test-utilities/run task-platform -q tests/test_engines.py
./test-utilities/run agent-framework \
  test_platform_tasks.PlatformTaskRouteTests.test_langgraph_tool_propagates_trusted_lineage
```

`chatbot-e2e` expects the required stack services to be running. Use
`./scripts/stack doctor` before that suite. Unit suites do not require the live
stack, although tests explicitly marked as integration tests may still require
their backing service.

`langgraph-e2e` also requires the live stack. It invokes the exact
`langgraph_submit` callable registered in Agent Framework under synthetic trusted
parent lineage, then asserts that `retrieval_answer` completes through the real
Gateway, Hatchet worker, memory service, and PostgreSQL-checkpointed graph. It
validates bounded rounds and child lineage without requiring a model to choose
the tool nondeterministically.

The older `/opt/dev-projects/test-utilities` image remains useful for generic
Playwright and bare pytest work. This project intentionally owns only
core-services orchestration and leaves dependency versions with each service.