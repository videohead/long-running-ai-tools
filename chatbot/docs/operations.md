# Operations contract

The project has one checkout and one production Compose entrypoint.
Its operational purpose is to keep a chat session as the control surface for
long-running project implementation: identity and model selection remain
chat-scoped, while Agent Framework owns tool work, checkpoints, and evidence.

| Purpose | Location or name |
| --- | --- |
| Source and deployment root | `/opt/core-services/chatbot` |
| Production Compose | `/opt/core-services/chatbot/compose.yaml` |
| Production project | `chatbot` |
| Production container | `chatbot-web-1` |
| Public loopback port | `127.0.0.1:3000` |
| Logs | `/opt/core-services/chatbot/logs` |
| Tool chain log map | [`../../docs/tool-chain-logging.md`](../../docs/tool-chain-logging.md) (platform doc, moved to `core-services/docs/`) |
| Credentials | `/etc/chatbot/secrets` |
| Public routing | `/opt/traefik/dynamic.yml` |

The project maintainer ownership is `videohead:optusers`. Runtime data uses the
service UID required by its container; credentials remain root-owned.

Release identity lives only in the immutable `image:` tag inside
[`compose.yaml`](../compose.yaml), which is the single source of truth for
which release is deployed. There is no release framework, candidate project,
or separate manifest; updating the tag and running
`docker compose up -d web` from `/opt/core-services/chatbot` is the entire deploy
procedure.

Chat history remains in the existing PostgreSQL database behind `litellm_db`.
This deployment does not create, replace, or remove that database or its
volume.

Authentication data (the `User` table) is stored in a dedicated PostgreSQL
instance (`chatbot-auth-db`, host port `127.0.0.1:5434`) managed by the
chatbot compose project. The auth-service (`chatbot-auth-fastapi-1`,
host port `127.0.0.1:8002`) provides registration, login, and token endpoints
against this database.

## Model routing

The chatbot uses LiteLLM directly at `127.0.0.1:4200`, with
`local/spark-qwen4-35b-a3b-basalt` as the configured default. At startup, the
web container compares that exact model ID with LiteLLM's advertised model
list. If it is absent, the container selects the advertised chat model with
the lowest combined input and output token cost. Models without price metadata
sort after priced models. This is a catalog check, not an inference audit. The
resolved default is returned to the browser so stale model cookies are corrected.
Picker selections remain the conversational and delegated model. Model changes
require explicit user approval: the chatbot asks the user to select another
model in the picker and resend, rather than silently substituting one. A
tool-disabled model can still answer ordinary questions; host work requires the
user to choose a tool-capable model. Explicit `/durable` requests with a
tool-disabled model return the approval prompt without submitting work. An
unavailable selection or a 60-second zero-activity stall also prompts instead
of automatically failing over. Existing harness work must be checked before
retrying; changing the picker does not migrate or restart an active task.
Delegated Agent Framework tasks inherit the pinned model from the chat.
Title generation always uses the configured default and falls back to a
local text title if that request fails. If the default is absent from the
inventory, the selector does not automatically choose a remote model.

The Agent Framework harness uses the same LiteLLM endpoint and model inventory
directly. Durable and legacy delegations forward the chat's pinned model ID;
Agent Framework uses that explicit override across its planner, generator, and
evaluator stages.

Delegated task progress renders inline in the assistant message as a compact
activity line and step timeline. Final Agent Framework output is not shown as a
generic tool card: normal assistant prose wins, and the harness report is used
as an inline Markdown fallback only when no prose was emitted. This avoids
duplicate reports while keeping failed or unverified fallback output visibly
distinct. Delegation prompts, tool inputs, correlation IDs, and full backend
diagnostics remain in structured chatbot and Agent Framework logs rather than
the end-user transcript.

Explicit `/durable` reports are saved with UUID message IDs before the progress
endpoint marks delivery complete. Terminal snapshots remain available for one
hour so open chats can retrieve the persisted report without a refresh. A later
task can replace a terminal snapshot. Delivery failure remains visible rather
than being reported as successful completion. The progress registry is still
process-local: restarting the web service loses active subscriptions, but
already persisted reports remain in chat history.

Chat history shows the latest recorded task outcome beside each thread title:
blue for running, green for verified, amber for partial verification or input
needed, red for a failed task or report-delivery failure, and gray for cancelled
or unknown outcomes. Icons and tooltips distinguish these states without relying
on color. History refreshes every ten seconds while visible. Live registrations
take precedence over saved outcomes; completion of report delivery alone is not
verified task success. Saved task-status parts use the existing message JSON
column and are removed from model-facing context. Older durable report wrappers
and delegation tool outputs are recognized where available. Threads without
recorded task evidence have no indicator; absence of an indicator is not success.
Active status and delivery failures held only in the process registry do not
survive a web-process restart. Opening a thread shows its existing task report;
this is a latest-outcome indicator, not a complete run audit log.

Agent Framework and Task Platform failures render as operational prose, not
fenced code or raw tracebacks. Structured `task_platform_failure` metadata is
reduced to the failing stage/code, specific cause, whether any host work may
have started, and safe retry guidance. Historical unclassified failures are
normalized when enough operator evidence is available; full tracebacks remain
in service logs.

Each chat persists its own selected model in browser storage and assistant
message attribution. New chats inherit the most recent selection as a default,
but sending a message pins that selection to the new chat ID. Durable platform
delegations forward the same model to Agent Framework. Overlap protection is
per chat/session, so navigating to **New chat** leaves an existing durable run
active and permits another chat to use a different model concurrently.

The authenticated `/health` page reads model I/O and cost directly from
LiteLLM&apos;s native `/spend/logs/v2` endpoint using the existing server-side
`chatbot` virtual key. It does not maintain separate token counters or expose
the key to the browser. LiteLLM scopes returned rows to that key, so the health
view labels the section as this chatbot key&apos;s traffic. The key keeps
`llm_api_routes` plus explicit read access to `/spend/logs/v2`.

For frequent project work, use explicit profile tags such as `@audiobrain` or
`@videobrain` in `/durable` requests. See the platform
[structured task cookbook](../../docs/structured-task-cookbook.md) for complete
tag listings, request templates, Task Gateway JSON, and LangGraph examples.
See [long-running project work](../../docs/long-running-project-work.md) for
the completion, partial-effect, and continuation contract.
