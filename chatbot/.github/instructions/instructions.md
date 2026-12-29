---
applyTo: "chatbot/**"
---
# Chatbot instructions

The chatbot is the authenticated front door for long-running project-work
sessions. It owns the user-visible conversation, per-chat model selection,
streaming, progress presentation, and delegation to Agent Framework. It must
not own host filesystem, shell, Docker, or Browser MCP execution.

Read:

- [`../../../docs/long-running-project-work.md`](../../../docs/long-running-project-work.md)
- [`../../../docs/pipeline-stages.md`](../../../docs/pipeline-stages.md)
- [`../../../docs/agent-task-routing.md`](../../../docs/agent-task-routing.md)
- [`../../../docs/durable-progress-streaming.md`](../../../docs/durable-progress-streaming.md)
- [`../../README.md`](../../README.md)
- [`../../docs/operations.md`](../../docs/operations.md)

## Execution contract

- Use `delegateToAgentFramework` for host, browser, complex multi-step, and
  durable implementation work. The web process exposes application-owned tools
  only for application-local operations.
- Keep the chat UUID as the Agent Framework session identity. Keep the selected
  model scoped to that chat and forward it with platform and direct task
  submissions.
- A turn may have only one active Agent Framework execution. Identical
  delegations reuse their result; distinct requests are serialized in the
  same session rather than returning the first request's settled result.
- Configured platform operators use `/platform/tasks` through Task
  Gateway/Hatchet. Other authenticated users use the direct Agent Framework
  `/tasks` path.
- The UI polls for progress. A network or poll failure must not be rendered as
  proof that server-side work stopped.
- Report only files, commands, tests, and effects contained in verified task
  evidence. HTTP 200, tool narration, and a successful model stream are not
  completion proof. The final task report is gated by the tool-free evaluator;
  only the generator may have host/browser tools.
- If work may already have changed the host, preserve the same session and
  inspect it before continuing or retrying.

Implementation lives in
[`../../lib/ai/tools/delegate-agent-framework.ts`](../../lib/ai/tools/delegate-agent-framework.ts)
and the chat route under
[`../../app/(chat)/api/chat/`](../../app/%28chat%29/api/chat/).

## Model routing

All production chat requests use the OpenAI-compatible LiteLLM provider in
`lib/ai/providers.ts`. Do not reintroduce LiteLLM MCP auto-execution or inject
unexecutable MCP functions into the AI SDK tool list.

Do not assume a model is ready because it is present in the catalog. Preserve
the capability and availability checks, and validate changed behavior with the
focused model-selection and tool tests.

## Deployment and tests

Use Docker for the production service. Source changes require an image build and
recreation.

```bash
cd /opt/core-services
./scripts/stack start
./test-utilities/run chatbot-unit
./test-utilities/run chatbot-e2e
```

Run `./scripts/stack doctor` before live end-to-end tests. Follow the existing
TypeScript, AI SDK, Zod, structured-log, and UI patterns. Keep credentials in
Docker secrets or ignored environment files.
