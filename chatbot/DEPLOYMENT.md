# Chatbot deployment

`/opt/core-services/chatbot` is the only source and operations root for this
project. The service is the user-facing control surface for long-running
project-work sessions; it keeps each chat's identity and model selection while
Agent Framework performs delegated implementation and validation.

The production Compose entrypoint is
[`compose.yaml`](compose.yaml), whose project name is `chatbot` and whose
owned services are:

- `web`: the Next.js login, conversation, progress, and chat application.
- `auth-fastapi`: FastAPI authentication service for registration, login, and
  token management.
- `auth-postgres`: Dedicated PostgreSQL instance for the `User` table.

The live web container name is `chatbot-web-1`. Shared LiteLLM, PostgreSQL (chat history), and Agent Framework services remain
external dependencies.
Traefik routes the public site to `127.0.0.1:3000`; application operations do
not edit Traefik.

## Related service stack

To operate Chatbot together with LiteLLM and its PostgreSQL database, Task
Platform and Hatchet, Ubuntu and Browser MCP, the vector database, Agent
Framework, its session and memory services, and its MCP bridge, use the stack
lifecycle script at `/opt/core-services/scripts/stack`:

```bash
/opt/core-services/scripts/stack start
/opt/core-services/scripts/stack stop
/opt/core-services/scripts/stack restart
/opt/core-services/scripts/stack status
```

These commands coordinate the existing Compose projects; they do not merge
their containers or volumes. Start waits for each service's Docker health
check in dependency order. Stop runs in reverse order. A failed start stops
the sequence and leaves any already-started services running for inspection.
Start creates missing containers from locally available images but does not
rebuild, pull, or recreate existing containers. The shared MCP key is
initialized if absent and preserved otherwise. Deploy configuration or image
changes through the owning project's Compose commands separately. Traefik,
the separately managed model server, Dify, and other services are not included.
Stopping PostgreSQL also interrupts any other clients using the shared database.

Traefik routes `/` to Chatbot, `/litellm` to LiteLLM, `/agent-framework` to
Agent Framework, and `/agent-framework-mcp` to its MCP bridge. Ubuntu MCP has no
public Traefik route and remains on `127.0.0.1:8001`; other local processes
can also reach it. The Agent Framework HTTP route is exposed without device
authentication. Traefik is not part of the stack lifecycle command.

Project source and operations files are owned by `videohead:optusers`; the
setgid project directories keep new files in `optusers`. Runtime logs and
generated media remain owned by the UID used by the web process.

## Operator commands

Run these from `/opt/core-services/chatbot` in an ordinary Spark host terminal:

```bash
docker compose config --quiet        # validate
docker compose up -d web             # start or recreate the web service
docker compose logs -f web          # follow logs
docker compose restart web           # restart in place
docker compose down                  # stop the stack (add -v only if you
                                    # intend to also delete project volumes;
                                    # never do this for chatbot operations)
```

The Compose file is the deployment authority for the image, environment, ports,
secrets, and volumes. Runtime settings are overlaid from ignored `.env.local`;
secrets are host files mounted by Docker. There is no separate release
framework. To deploy a new build, update the `image:` tag in
[`compose.yaml`](compose.yaml) and run `docker compose up -d web`.

## Runtime and credentials

Application logs live in `/opt/core-services/chatbot/logs`. Persistent chat
data belongs to PostgreSQL; runtime artifacts belong to their owning service.

Credential files live under `/etc/chatbot/secrets`. They are never placed in
Compose environment files, Git, image layers, command arguments, or logs. The
web container receives only the secret files it needs: the auth secret, the
PostgreSQL password, and the LiteLLM client key.

Never run `docker compose down -v`, a blanket Docker prune, or delete the
shared LiteLLM/PostgreSQL volumes as part of chatbot operations.

## Host project execution

Chat requests use SDK-owned tool execution and delegate
host edits to the external Agent Framework service. Do not mix those functions
with LiteLLM's MCP auto-execution: the gateway tries to execute application
functions it does not own, generating false failures and duplicate tool calls.
The application provider never injects MCP gateway tools, even when no
application tools are active: otherwise models call functions the SDK cannot
execute and receive `AI_NoSuchToolError` with an empty available-tools list.
Qwen 4 35B A3B Basalt has a verified tool-capability override because the
generated catalog does not contain the locally routed deployment ID. Truly
tool-disabled models receive a no-tools prompt rather than instructions to call
the harness. The model picker identifies
`local/spark-qwen4-35b-a3b-basalt` as the model on this Spark and shows
it only when advertised by the main LiteLLM proxy.
The account-scoped workspace setting does not govern `/opt` access.
Do not reintroduce direct MCP tools into the web process. Multiple delegation
calls in one chat turn share one execution; overlapping tasks for the same
session are rejected or observed rather than started as a duplicate run.

Configured platform operators use Task Gateway/Hatchet supervision. Other
users use the direct Agent Framework `/tasks` path. Both return progress and a
terminal report through submit/poll contracts. The chatbot can continue
polling for up to 24 hours; the inner Agent Framework run has its own stage and
time budgets documented in
[`../docs/harness-invocation-budget.md`](../docs/harness-invocation-budget.md).

A legacy or malformed response without completion metadata is unverified, not
a success. A handled request is not proof that code was integrated or tests
passed: the assistant must report only evidence in the final harness report.
Incomplete and failed calls may have applied partial changes; inspect the
project and saved session before retrying. Host implementation requests must
not silently fall back to paste-in artifacts.

See
[`../docs/long-running-project-work.md`](../docs/long-running-project-work.md)
for the canonical session and completion contract.
