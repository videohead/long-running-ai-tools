FROM python:3.12-slim

# curl is needed for the container healthcheck.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /var/cache/fastembed \
    && chown 1001:1005 /var/cache/fastembed

WORKDIR /app

# Install dependencies first for better layer caching.
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Copy the application, session-store API/client, pipeline, task runner,
# context lifecycle, and memory API/client modules. Every module that app.py
# imports at load time MUST be listed here -- a missing file is an
# ImportError at container start, not a build error.
COPY app.py mcp_bridge.py mcp_http_bridge.py \
    session_service.py session_store_client.py postgres_store.py \
    pipeline.py task_runner.py platform_tasks.py context_manager.py \
    memory_service.py memory_client.py project_profiles.py telemetry.py \
    agent_loader.py ./

# First-class pipeline agent definitions (planner/generator/evaluator/harness
# .agent.md + the shared-ops include) loaded by agent_loader at import time.
COPY agents/ ./agents/

ENV PORT=8000

EXPOSE 8000

# Runs as the host user (videohead:optusers) via compose `user:` so the
# bind-mounted ./data volume is writable.

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
