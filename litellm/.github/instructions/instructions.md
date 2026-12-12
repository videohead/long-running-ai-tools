---
applyTo: "litellm/**"
---
# LiteLLM instructions

LiteLLM is Core Services' OpenAI-compatible model gateway. It owns model
inventory, provider routing, credentials, spend/usage, and inference health. It
does not own project planning, task state, MCP execution, or completion
verification.

Read:

- [`../../../docs/long-running-project-work.md`](../../../docs/long-running-project-work.md)
- [`../../../docs/model-probe.md`](../../../docs/model-probe.md)
- [`../../README.md`](../../README.md)
- [`../../../.github/architecture-summary.md`](../../../.github/architecture-summary.md)

## Deployment contract

- Run the proxy and PostgreSQL only in Docker.
- Keep the proxy and database on loopback except for the explicit `ai-mesh`
  integration network.
- Keep provider keys under `/opt/provider-keys` or other approved secret
  mounts. `DATABASE_URL`, `LITELLM_MASTER_KEY`, and provider credentials must
  not enter source or docs.
- Model configuration source is `config.yaml` plus the deployed model
  inventory. Verify both rather than documenting routes from stale examples.
- A listed model is not automatically healthy or tool-capable. Test discovery,
  inference, and function-calling separately.

## Consumer behavior

Chatbot and Agent Framework call LiteLLM independently. Agent Framework's
request-selected model overrides its planner, generator, and evaluator
clients. Do not add MCP tool execution to LiteLLM for the chatbot path; the
AI SDK and Agent Framework own their respective tool execution.

## Validation

```bash
cd /opt/core-services
./scripts/stack start
cd litellm
docker compose config --quiet
docker compose ps
curl -fsS http://127.0.0.1:4200/health/liveliness
```

When model routing changes, run the authenticated model capability probe and a
focused durable delegation canary before calling the route ready.
