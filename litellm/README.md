# LiteLLM

This project is the shared OpenAI-compatible model gateway for Core Services.
It gives the chatbot and Agent Framework a stable model endpoint while keeping
provider credentials and provider-specific routing behind a Docker-managed
proxy.

LiteLLM performs inference routing, model inventory, and usage accounting. It
does not plan project work, own task state, or execute host and browser tools.
Long-running execution belongs to the chat session and Agent Framework task
contracts described in
[`../docs/long-running-project-work.md`](../docs/long-running-project-work.md).

## Deployment

Run only through Docker. The integrated lifecycle command is:

```bash
cd /opt/core-services
./scripts/stack start
./scripts/stack status
```

For focused operation:

```bash
cd /opt/core-services/litellm
docker compose up -d
docker compose ps
docker compose logs -f litellm
docker compose down
```

The proxy is available on `127.0.0.1:4200`, and PostgreSQL is published on
`127.0.0.1:5433`. LiteLLM also joins the external `ai-mesh` network for
model-side integrations. Do not expose either database or proxy directly to
the LAN or public internet without an independent authorization design.

## Configuration

- [`config.yaml`](config.yaml) defines the deployed model routes and provider
  adapters.
- [`docker-compose.yml`](docker-compose.yml) pins the LiteLLM image and
  publishes loopback ports.
- [`entrypoint.sh`](entrypoint.sh) prepares model/runtime configuration before
  the proxy starts.
- `.env` holds deployment values and is intentionally ignored.
- `.env.example` is the source-controlled shape for required settings.
- Provider keys are mounted read-only from host-managed paths.

The LiteLLM master key is required by Core Services clients. Store deployment
keys in the designated secret files, not in Git, chat payloads, task state, or
memory.

## Consumers

The chatbot uses LiteLLM for ordinary responses. Agent Framework uses a separate
client per planner, generator, and evaluator stage, with request-selected model
overrides when supplied by the chat.

Model availability is distinct from capability readiness. A model can be
listed by LiteLLM without supporting the function-calling or tool behavior a
workflow needs. Use the chatbot probe endpoint and live canaries where model
behavior matters:

```bash
curl -fsS http://127.0.0.1:4200/health/liveliness
```

See [`../docs/model-probe.md`](../docs/model-probe.md) for the authenticated
capability probe contract.

## Persistence and shared failure domain

LiteLLM stores model routing and usage data in its PostgreSQL service. The
chatbot also has a separate logical database and user on the same PostgreSQL
server. Treat this as a shared host/database failure domain even though data
and credentials are separated logically.

Avoid running host schema or data maintenance through Agent Framework unless it
is an explicit operational task with a reviewed backup and recovery plan.

## Changing models

When adding or replacing a model:

1. Update `config.yaml` without committing credentials.
2. Recreate the LiteLLM container.
3. Confirm model discovery and liveness.
4. Run the authenticated capability probe.
5. Verify a simple chat and one long-running tool-capable delegation.
6. Check usage and error classification logs.

Do not infer that a project task can use a newly listed model until the
function-calling path is exercised.

For architecture ownership, see
[`../.github/architecture-summary.md`](../.github/architecture-summary.md).
The upstream LiteLLM project documentation is useful for product features, but
this README and the deployed Compose/configuration files define this local
installation.
