# LiteLLM — Authentication & Local-Service Notes

_Last updated: 2026-11-18_

This file records how LiteLLM's authentication was reworked (~2026-11-16) and how
the proxy is now run as a local Docker service.

## 1. How authentication was changed

The change moved **provider credentials out of the committed config / `.env` and
into a root-only, read-only mounted directory**, loaded at container start by a
wrapper entrypoint. Client-facing auth (the master key) is unchanged.

### Provider credentials (upstream API keys) — the main change
- Credentials now live in **`/opt/provider-keys/`** on the host (root-only, `0600`):
  - `api.key`  → `NVIDIA_INFERENCE_API_KEY` (NVIDIA Inference / NIM, `sk-...`)
  - `hub.key`  → `NGC_API_KEY` (NVIDIA NGC Hub, `ihub_api...`)
- The directory is mounted **read-only** into the container at the same path.
- A custom wrapper, **`entrypoint.sh`**, runs before the stock image entrypoint:
  - reads each single-line secret file (stripping whitespace),
  - exports the value **only if not already set** (`set_if_unset`), so a local/dev
    override in the environment still wins,
  - logs a masked confirmation (`len=`, `prefix=`) — never the value — so
    misconfiguration is visible in `docker logs litellm`,
  - then `exec`s the stock `docker/prod_entrypoint.sh`.
- Net effect: secrets no longer sit in `config.yaml` or a committed `.env`; they are
  injected from the host at start.

### Client-facing auth (master key) — unchanged
- All clients authenticate with `Authorization: Bearer <LITELLM_MASTER_KEY>`.
- The master key is defined in `/opt/core-services/litellm/.env` (`LITELLM_MASTER_KEY`) and is
  also passed explicitly via the `environment:` block in `docker-compose.yml`.
- Model list is **DB-driven** (`store_model_in_db: true`), not file-driven — manage
  models via the Admin API, not by editing `config.yaml`.

## 2. How LiteLLM is started as a local service

Run from `/opt/core-services/litellm`:

```bash
docker compose up -d
```

This brings up two containers (compose project `litellm`):

| Service | Image | Purpose |
|---|---|---|
| `litellm` | `ghcr.io/berriai/litellm:v1.106.2` | The proxy (runs `entrypoint.sh --config /app/config.yaml`) |
| `db` | `postgres:16` | Model/config store (`litellm` DB, user `llmproxy`) |

Key runtime details:
- **Port:** host `127.0.0.1:4200` → container `4000` (loopback-only).
- **Volumes (all read-only):** `config.yaml`, `entrypoint.sh`, and
  `/opt/provider-keys` (the provider credentials).
- **Env:** `STORE_MODEL_IN_DB=True`, `DATABASE_URL` (points at the `db` service),
  `LITELLM_MASTER_KEY`, `LITELLM_LOCAL_MODEL_COST_MAP=True`.
- **Healthcheck:** `GET /health/liveliness` on `:4000` inside the container.
- **Restart policy:** `unless-stopped`.

### Verify it is up

```bash
# container status
docker compose ps

# liveness (from host, via the mapped port)
curl -s http://127.0.0.1:4200/health/liveliness

# confirm provider keys were loaded (masked) at start
docker logs litellm-litellm-1 2>&1 | grep -iE "entrypoint|loaded|WARNING"

# list models (DB-driven) using the master key
curl -s -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  http://127.0.0.1:4200/model/info
```

### Current live state (as of 2026-11-18)
- `litellm` container: **Up (healthy)**, created 2026-11-17, port `127.0.0.1:4200→4000`.
- `db` container: **Up (healthy)**.
- Entrypoint logs confirm both keys loaded:
  `NVIDIA_INFERENCE_API_KEY` (prefix `sk-2P7...`) and `NGC_API_KEY` (prefix `ihub_a...`).

## 3. Host-level (non-Docker) LiteLLM process

A **separate, host-level LiteLLM instance** was running outside of Docker,
listening on `0.0.0.0:4000` (all interfaces). It was **manually killed** by the
user around 2026-11-15/16 and is **no longer running**.

### How it was likely started
- The LiteLLM source checkout lives at `/opt/core-services/litellm/litellm/` (the `litellm`
  package directory inside the repo).
- Running `python3 -c "import litellm"` from `/opt/core-services/litellm` resolves to that
  source checkout — no pip install, no venv, no system package involved.
- The process was most likely started with something like:
  ```bash
  cd /opt/core-services/litellm
  python3 -m litellm --config config.yaml
  ```
  or by invoking the `litellm` CLI entry-point directly from the source tree.

### Evidence
- **Bash history** contains many `curl` commands hitting
  `http://127.0.0.1:4000/` directly (port **4000**, not the Docker-mapped
  **4200**). These could only reach a host-level process, not the Docker
  container.
- **`ss -ltnp`** showed a `0.0.0.0:4000` listener that was **not** the Docker
  port mapping (Docker maps host `4200` → container `4000`).
- **No installation found anywhere** on the host:
  - Not in any venv (searched all venvs under `/opt` and `/home`).
  - Not in user site-packages (`~/.local/lib/python3.12/site-packages/`).
  - Not in system locations (`/usr/lib/python3/dist-packages/`,
    `/usr/local/lib/`, `/usr/local/bin/`, `/usr/bin/`).
  - No systemd service, no nohup/screen/tmux artifacts.
- **No OOM-kill** recorded in `dmesg` — the process was terminated manually.

### Why it mattered
- The host-level instance on `0.0.0.0:4000` was **distinct** from the Docker
  container (which listens on container-internal `4000`, mapped to host `4200`).
- While both were running, `curl http://127.0.0.1:4000/` hit the host-level
  process, while `curl http://127.0.0.1:4200/` hit the Docker container.
- After the host-level process was killed, only the Docker container remains,
  reachable at `127.0.0.1:4200`.
