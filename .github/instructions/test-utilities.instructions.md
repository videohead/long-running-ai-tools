---
name: "Core Services Test Utilities"
description: "Use when running or extending tests under /opt/core-services. Keeps tests Docker-only, service-pinned, and isolated from deployment secrets."
applyTo: "{test-utilities/**,task-platform/**,agent-framework-service/**,chatbot/**}"
---
# Core Services test instructions

Run supported suites through `/opt/core-services/test-utilities/run`:

```bash
./test-utilities/run task-platform
./test-utilities/run agent-framework
./test-utilities/run langgraph-e2e
./test-utilities/run chatbot-unit
./test-utilities/run chatbot-e2e   # live stack; ./scripts/stack doctor first
./test-utilities/run all
```

Pass native test selectors after a suite name:

```bash
./test-utilities/run chatbot-unit tests/unit/delegation-stream-cards.test.ts
./test-utilities/run agent-framework test_task_runner.TaskRunnerTests
```

Do NOT hand-roll Playwright/node containers for chatbot tests (e.g. `docker
run node:22 npx playwright ...`): the slim node images lack the browser system
dependencies and the version drift produces confusing failures. The
`chatbot-unit`/`chatbot-e2e` suites already use the Dockerfile's pinned
Playwright stage (`mcr.microsoft.com/playwright:v1.61.1-noble`) with browsers
and deps baked in.

- Keep runtime dependencies pinned by their owning service. Do not add Agent
  Framework, LangGraph, or chatbot packages to a generic shared toolbox image.
- Use read-only source mounts for Python suites and disposable containers for
  test-only dependencies.
- Never mount deployment `.env` files or tokens into unit-test containers.
  Overlay non-secret local test settings when an SDK reads dotenv files during
  import or test collection.
- Use the chatbot Dockerfile's pinned Playwright test stage for Node and browser
  tests. Do not use an unrelated global pnpm or Playwright version.
- `chatbot-e2e` may use the live loopback stack; run `./scripts/stack doctor`
  first. Unit suites should not depend on live services unless explicitly
  marked as integration tests.
- Authenticated e2e tests use the test-only dummy login: `E2E_AUTH_EMAIL` /
  `E2E_AUTH_PASSWORD` in `chatbot/.env.local` (documented in `.env.example`).
  The credentials provider checks them BEFORE the real auth service and only
  when `NODE_ENV !== "production"`. Shared helper:
  `chatbot/tests/e2e/helpers/auth.ts` (`loginAsDummyUser`, `authenticatedPage`
  fixture). Never put real credentials in e2e tests.
- `langgraph-e2e` is the live Agent Framework local-tool canary for
  `retrieval_answer`. It verifies Gateway/Hatchet/LangGraph execution and child
  lineage without relying on nondeterministic model tool selection.
- Add a suite only when it owns a distinct dependency environment or test
  command. Prefer extending the runner over copying orchestration into each
  service.
- Prefer tests that prove durable task ownership, recovery, and observable
  project effects. Do not use a model's success-shaped prose as an assertion;
  verify state, files, process output, task lineage, and terminal status.