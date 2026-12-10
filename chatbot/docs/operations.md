# Operations contract

The project has one checkout and one production Compose entrypoint.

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
`local/spark-qwen4-35b-a3b-nvfp4-dflash2` as the configured default. Remote
models in the selector require an explicit selection, which is remembered in
the browser until changed.
Title generation always uses the configured default and falls back to a
local text title if that request fails. If the default is absent from the
inventory, the selector does not automatically choose a remote model.

The Agent Framework harness uses the same LiteLLM endpoint and model inventory
directly.
