# Chatbot deployment

`/opt/core-services/chatbot` is the only source and operations root for this
project. The production Compose entrypoint is
[`compose.yaml`](compose.yaml), whose project name is `chatbot` and whose
owned services are:

- `web`: the Next.js login, conversation, upload, and chat application.
- `auth-fastapi`: FastAPI authentication service for registration, login, and
  token management.
- `auth-postgres`: Dedicated PostgreSQL instance for the `User` table.

The live web container name is `chatbot-web-1`. Shared LiteLLM, PostgreSQL
(chat history), and Agent Framework services remain external dependencies.
Traefik routes the public site to `127.0.0.1:3000`; application operations do
not edit Traefik.

## Related service stack

To operate Chatbot together with LiteLLM and its PostgreSQL database, Ubuntu
and Browser MCP, the vector database, Agent Framework, its session and memory
services, and its MCP bridge, use the stack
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

The compose file is fully self-contained: the image tag, environment, ports,
secrets, and volumes are all inline. There is no env file and no release
framework; the image tag in the file is the single source of truth for which
release is deployed. To deploy a new build, update the `image:` tag in
[`compose.yaml`](compose.yaml) and run `docker compose up -d web`.

## Runtime and credentials

Application logs live in `/opt/core-services/chatbot/logs`; generated images
and videos live in `/opt/core-services/chatbot/generated-media`. Both paths
are ignored by Git.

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
Qwen 3.8 Flash Next has a verified tool-capability override because the
generated catalog incorrectly marks it tool-disabled. Truly tool-disabled
models receive a no-tools prompt rather than instructions to call the harness.
The model picker distinguishes `local/spark-qwen3.8-27b` (this Spark) from
`local/qwen3.8-27b-nvfp4` (the LiteLLM service at `10.0.0.250:4000`). Both
are shown only when advertised by the main LiteLLM proxy and are conservatively
marked as tool-disabled in the chatbot.
The account-scoped workspace setting does not govern `/opt` access.
Keep `CHATBOT_ENABLE_DIRECT_MCP_TOOLS=false`: local MCP stubs do not execute
host edits. Multiple delegation calls in one chat turn share one execution;
the harness rejects overlapping requests for the same conversation with HTTP
409 rather than running or queuing conflicting work.

The harness continues open todos for up to three passes and eight minutes.
The web caller allows 510 seconds (within the chat route's 600-second budget).
Its response distinguishes `completed` from `incomplete` and lists remaining
tasks. A legacy response without completion metadata is unverified, not a
success. A handled request is not proof that code was integrated or tests
passed: the assistant must report only evidence in the final harness report.
Incomplete and failed calls may have applied partial changes; inspect the
project and saved session before retrying. Host implementation requests must
not silently fall back to paste-in artifacts.
