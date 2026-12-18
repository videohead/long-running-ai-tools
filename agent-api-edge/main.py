"""Agent API edge: authenticated HTTP facade in front of Agent Framework.

Exposes the Agent Framework task capabilities to external chat-capable
clients (songbrain, audiobrain/videobrain via controlbrain, VSCode helper,
later WorldGraphStudio) as plain HTTP. One contract, built once, reused by
every client. See /opt/core-services/docs/agent-api-client-contract.md.

Design constraints (resolved 2026-12-13):
- Reuse the chatbot auth layer: callers present a JWT from auth-fastapi
  (:8002). Plain user logins; no per-client service accounts.
- The MCP bridge is NOT the external surface.
- Chatbot is untouched: this service is additive and loopback-only.
- Every request carries a `caller` tag used for correlation logging.

Endpoints:
  GET  /health                          liveness
  GET  /project-profiles                discover project tags (passthrough)
  POST /tasks                           submit a task (202)
  GET  /tasks/session/{session_id}      poll session task state (passthrough)
  POST /tasks/session/{session_id}/resume  resume a paused task with input
  POST /tasks/{task_id}/cancel          cancel an active task (passthrough)
  GET  /runs/{session_id}/progress      poll live progress (passthrough)
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from typing import Annotated, Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("agent-api-edge")

AF_BASE_URL = os.environ.get("AF_BASE_URL", "http://127.0.0.1:8000")
AUTH_BASE_URL = os.environ.get("AUTH_BASE_URL", "http://127.0.0.1:8002")
EDGE_PORT = int(os.environ.get("AGENT_API_EDGE_PORT", "8030"))

# Correlation header forwarded to Agent Framework so its trace events carry
# the originating client. MAF ignores unknown headers; this is additive.
CALLER_HEADER = "x-agent-api-caller"

# Session ids are client-controlled; keep them URL- and store-safe.
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

app = FastAPI(title="agent-api-edge", version="0.1.0")

_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0))
    return _client


@app.on_event("shutdown")
async def _shutdown() -> None:
    if _client is not None:
        await _client.aclose()


class TaskRequest(BaseModel):
    """External client task submission. Superset of the MAF contract fields
    clients are allowed to set; identity fields are derived, not accepted."""

    message: str = Field(..., description="The task description / user request.")
    session_id: str | None = Field(
        default=None,
        description="Client-owned session id (one per conversation). Generated if absent.",
    )
    caller: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Client identifier for correlation (e.g. songbrain, vscode).",
    )
    model: str | None = Field(default=None, description="Optional model override.")
    run_id: str | None = Field(
        default=None,
        description="Client-generated trace id for cross-service correlation.",
    )
    local_context: str | None = Field(
        default=None,
        max_length=4000,
        description="Bounded description of the client's live project state.",
    )


class ResumeRequest(BaseModel):
    user_input: str = Field(..., min_length=1, max_length=8000)
    caller: str = Field(..., min_length=1, max_length=64)


async def _authenticate(authorization: str | None) -> dict[str, Any]:
    """Validate the caller's JWT against the chatbot auth service.

    The auth service exposes GET /api/users/me behind OAuth2 bearer auth and
    returns {"email", "id"} for a valid token. We mirror the NextAuth pattern:
    validate the token, derive the subject from the returned identity.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="empty bearer token")
    try:
        res = await _http().get(
            f"{AUTH_BASE_URL}/api/users/me",
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.HTTPError as exc:
        logger.warning("auth service unreachable: %s", exc)
        raise HTTPException(status_code=503, detail="auth service unavailable") from exc
    if res.status_code != 200:
        raise HTTPException(status_code=401, detail="invalid authentication credentials")
    try:
        identity = res.json()
    except ValueError:
        raise HTTPException(status_code=503, detail="auth service returned invalid response")
    email = str(identity.get("email") or "")
    if not email:
        raise HTTPException(status_code=401, detail="invalid authentication credentials")
    return {"email": email, "id": str(identity.get("id") or "")}


def _validate_session_id(session_id: str) -> str:
    if not _SESSION_ID_RE.match(session_id):
        raise HTTPException(
            status_code=400,
            detail="session_id must match [A-Za-z0-9_.:-] and be at most 128 chars",
        )
    return session_id


def _compose_message(req: TaskRequest) -> str:
    """Project tags in the message drive MAF profile resolution
    (resolve_project_profiles). Local context is appended as a bounded
    block so the agent sees what the user is working on without the client
    dumping unbounded store state."""
    message = req.message.strip()
    if req.local_context and req.local_context.strip():
        message = (
            f"{message}\n\n"
            "<client_context>\n"
            f"{req.local_context.strip()[:4000]}\n"
            "</client_context>"
        )
    return message


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "healthy", "service": "agent-api-edge"}


@app.get("/project-profiles")
async def project_profiles(
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    """Let a client discover which project tags exist before submitting."""
    await _authenticate(authorization)
    try:
        res = await _http().get(f"{AF_BASE_URL}/project-profiles")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    return JSONResponse(status_code=res.status_code, content=res.json())


@app.post("/tasks", status_code=202)
async def submit_task(
    req: TaskRequest,
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    identity = await _authenticate(authorization)
    session_id = _validate_session_id(req.session_id or f"edge-{uuid.uuid4().hex[:12]}")
    run_id = req.run_id or uuid.uuid4().hex

    body: dict[str, Any] = {
        "message": _compose_message(req),
        "session_id": session_id,
        "run_id": run_id,
        # Identity is derived from the validated token, never taken from the body.
        "subject_id": identity["email"],
        "chat_id": session_id,
    }
    if req.model:
        body["model"] = req.model

    logger.info(
        "task submitted caller=%s session=%s subject=%s",
        req.caller, session_id, identity["email"],
    )
    try:
        res = await _http().post(
            f"{AF_BASE_URL}/tasks",
            json=body,
            headers={CALLER_HEADER: req.caller},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    if res.status_code != 202:
        logger.warning("MAF submit failed: %s %s", res.status_code, res.text[:200])
        return JSONResponse(status_code=res.status_code, content=res.json())
    data = res.json()
    data["caller"] = req.caller
    return JSONResponse(status_code=202, content=data)


@app.get("/tasks/session/{session_id}")
async def task_status(
    session_id: str,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    await _authenticate(authorization)
    _validate_session_id(session_id)
    try:
        res = await _http().get(f"{AF_BASE_URL}/tasks/session/{session_id}")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    return JSONResponse(status_code=res.status_code, content=res.json())


@app.post("/tasks/session/{session_id}/resume")
async def resume_task(
    session_id: str,
    req: ResumeRequest,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    await _authenticate(authorization)
    _validate_session_id(session_id)
    logger.info("task resume caller=%s session=%s", req.caller, session_id)
    try:
        res = await _http().post(
            f"{AF_BASE_URL}/tasks/session/{session_id}/resume",
            json={"user_input": req.user_input},
            headers={CALLER_HEADER: req.caller},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    return JSONResponse(status_code=res.status_code, content=res.json())


@app.post("/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    await _authenticate(authorization)
    try:
        res = await _http().post(f"{AF_BASE_URL}/tasks/{task_id}/cancel")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    return JSONResponse(status_code=res.status_code, content=res.json())


@app.get("/runs/{session_id}/progress")
async def run_progress(
    session_id: str,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    await _authenticate(authorization)
    _validate_session_id(session_id)
    try:
        res = await _http().get(f"{AF_BASE_URL}/runs/{session_id}/progress")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    return JSONResponse(status_code=res.status_code, content=res.json())


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=EDGE_PORT)