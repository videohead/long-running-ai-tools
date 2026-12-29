"""Authenticated external facade for Agent Framework.

The service preserves the existing task API and also exposes the subset of
OpenAI-compatible endpoints used by Open WebUI and OpenAI-compatible Copilot
harnesses. Bearer credentials may be static API keys or JWTs validated by the
chatbot authentication service.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from collections.abc import AsyncIterator
from typing import Annotated, Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(levelname)s %(message)s")
logger = logging.getLogger("agent-api-edge")

AF_BASE_URL = os.environ.get("AF_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
AUTH_BASE_URL = os.environ.get("AUTH_BASE_URL", "http://127.0.0.1:8002").rstrip("/")
LITELLM_BASE_URL = os.environ.get(
    "LITELLM_BASE_URL", "http://127.0.0.1:4200/v1"
).rstrip("/")
EDGE_PORT = int(os.environ.get("AGENT_API_EDGE_PORT", "8030"))
CALLER_HEADER = "x-agent-api-caller"
DEFAULT_MODEL = os.environ.get("AGENT_API_MODEL_ID", "core-services-agent")
POLL_INTERVAL_SECONDS = max(
    0.1, float(os.environ.get("AGENT_API_POLL_INTERVAL_SECONDS", "1"))
)
COMPLETION_TIMEOUT_SECONDS = max(
    1.0, float(os.environ.get("AGENT_API_COMPLETION_TIMEOUT_SECONDS", "1800"))
)
STATIC_API_KEYS = tuple(
    key.strip()
    for key in os.environ.get("AGENT_API_KEYS", "").split(",")
    if key.strip()
)
for _api_key in STATIC_API_KEYS:
    if len(_api_key.encode("utf-8")) < 32:
        raise RuntimeError("Each AGENT_API_KEYS value must be at least 32 bytes")


def _load_litellm_api_key() -> str:
    path = os.environ.get("LITELLM_API_KEY_FILE", "").strip()
    if not path:
        return ""
    key = Path(path).read_text(encoding="utf-8").strip()
    if not key:
        raise RuntimeError(f"LITELLM_API_KEY_FILE is empty: {path}")
    return key


LITELLM_API_KEY = _load_litellm_api_key()

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_TERMINAL_TASK_STATUSES = {"completed", "failed", "cancelled", "paused"}

app = FastAPI(title="agent-api-edge", version="0.2.0")
cors_origins = [
    origin.strip()
    for origin in os.environ.get("AGENT_API_CORS_ORIGINS", "").split(",")
    if origin.strip()
]
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Agent-Session-Id",
            "X-Agent-Api-Caller",
        ],
    )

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
    message: str = Field(
        ..., max_length=32000, description="The task description / user request."
    )
    session_id: str | None = None
    caller: str = Field(..., min_length=1, max_length=64)
    model: str | None = None
    run_id: str | None = None
    local_context: str | None = Field(default=None, max_length=4000)


class ResumeRequest(BaseModel):
    user_input: str = Field(..., min_length=1, max_length=8000)
    caller: str = Field(..., min_length=1, max_length=64)


class OpenAIMessage(BaseModel):
    role: str
    content: str | list[dict[str, Any]] | None = None


class OpenAIChatRequest(BaseModel):
    model: str
    messages: list[OpenAIMessage] = Field(min_length=1, max_length=256)
    stream: bool = False
    user: str | None = None
    session_id: str | None = None
    conversation_id: str | None = None
    metadata: dict[str, Any] | None = None


def _bearer_token(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="empty bearer token")
    return token


async def _authenticate(authorization: str | None) -> dict[str, str]:
    """Resolve static, chatbot, or LiteLLM bearer credentials."""
    token = _bearer_token(authorization)
    for configured in STATIC_API_KEYS:
        if hmac.compare_digest(token, configured):
            fingerprint = hashlib.sha256(configured.encode("utf-8")).hexdigest()[:16]
            return {
                "subject_id": f"api-key:{fingerprint}",
                "display_name": "api-key",
                "auth_source": "static-api-key",
            }

    auth_failure: int | None = None
    try:
        auth_response = await _http().get(
            f"{AUTH_BASE_URL}/api/users/me",
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.HTTPError as exc:
        logger.warning("auth service unreachable: %s", exc)
        auth_failure = 503
    else:
        auth_failure = auth_response.status_code
        if auth_response.status_code == 200:
            try:
                identity = auth_response.json()
            except ValueError as exc:
                raise HTTPException(
                    status_code=503, detail="auth service returned invalid response"
                ) from exc
            email = str(identity.get("email") or "")
            user_id = str(identity.get("id") or "")
            if not email or not user_id:
                raise HTTPException(
                    status_code=503, detail="auth service omitted user identity"
                )
            return {
                "subject_id": user_id,
                "display_name": email,
                "auth_source": "chatbot-auth",
            }

    litellm_identity = await _authenticate_litellm_key(token)
    if litellm_identity is not None:
        return litellm_identity
    if auth_failure == 403:
        raise HTTPException(status_code=403, detail="user is not authorized")
    if auth_failure == 503:
        raise HTTPException(
            status_code=503,
            detail="auth services unavailable: chatbot auth and LiteLLM validation failed",
        )
    raise HTTPException(status_code=401, detail="invalid authentication credentials")


async def _authenticate_litellm_key(token: str) -> dict[str, str] | None:
    """Validate a BYOK key against LiteLLM without exposing the internal key."""
    if not LITELLM_API_KEY:
        return None
    try:
        response = await _http().get(
            f"{LITELLM_BASE_URL}/models",
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.HTTPError as exc:
        logger.warning("LiteLLM auth validation unavailable: %s", exc)
        return None
    if response.status_code != 200:
        return None
    fingerprint = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    return {
        "subject_id": f"litellm-key:{fingerprint}",
        "display_name": "litellm-key",
        "auth_source": "litellm",
    }


def _validate_session_id(session_id: str) -> str:
    if not _SESSION_ID_RE.fullmatch(session_id):
        raise HTTPException(
            status_code=400,
            detail="session_id must match [A-Za-z0-9_.:-] and be at most 128 chars",
        )
    return session_id


def _compose_message(req: TaskRequest) -> str:
    message = req.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="message must not be empty")
    if req.local_context and req.local_context.strip():
        message = (
            f"{message}\n\n"
            "<client_context>\n"
            f"{req.local_context.strip()[:4000]}\n"
            "</client_context>"
        )
    return message


async def _fetch_task_session(session_id: str) -> dict[str, Any] | None:
    try:
        response = await _http().get(f"{AF_BASE_URL}/tasks/session/{session_id}")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail={
                "error": "task_lookup_failed",
                "status_code": response.status_code,
                "upstream": _safe_json(response),
            },
        )
    return _safe_json(response)


async def _require_session_owner(
    session_id: str, identity: dict[str, str]
) -> dict[str, Any] | None:
    state = await _fetch_task_session(_validate_session_id(session_id))
    if state is None:
        return None
    owner = str(state.get("subject_id") or "")
    if not _identity_owns(owner, identity):
        raise HTTPException(status_code=404, detail="task not found")
    return state


async def _require_task_owner(
    task_id: str, identity: dict[str, str]
) -> dict[str, Any]:
    try:
        response = await _http().get(f"{AF_BASE_URL}/tasks/{task_id}")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="task not found")
    if response.status_code != 200:
        raise HTTPException(status_code=502, detail="task lookup failed")
    state = _safe_json(response)
    owner = str(state.get("subject_id") or "")
    if not _identity_owns(owner, identity):
        raise HTTPException(status_code=404, detail="task not found")
    return state


def _identity_owns(owner: str, identity: dict[str, str]) -> bool:
    candidates = {identity["subject_id"], identity["display_name"]}
    return bool(owner) and any(
        hmac.compare_digest(owner, candidate) for candidate in candidates
    )


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return {"detail": response.text[:500]}


def _upstream_response(response: httpx.Response) -> JSONResponse:
    return JSONResponse(status_code=response.status_code, content=_safe_json(response))


def _caller_name(header: str | None, user_agent: str) -> str:
    source = (header or "").strip()
    if not source:
        lowered = user_agent.lower()
        if "open-webui" in lowered or "open_webui" in lowered:
            source = "open-webui"
        elif "copilot" in lowered:
            source = "github-copilot"
        else:
            source = "openai-compatible"
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]", "-", source)
    return cleaned.strip("-")[:64] or "openai-compatible"


@app.exception_handler(HTTPException)
async def openai_compatible_http_exception(
    request: Request, exc: HTTPException
) -> JSONResponse:
    if not request.url.path.startswith("/v1/"):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )
    code = "invalid_request_error"
    if exc.status_code in {401, 403}:
        code = "authentication_error"
    elif exc.status_code in {409, 429}:
        code = "conflict_error"
    elif exc.status_code >= 500:
        code = "api_error"
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "message": str(exc.detail),
                "type": code,
                "param": None,
                "code": exc.status_code,
            }
        },
        headers=exc.headers,
    )


async def _submit_task(
    identity: dict[str, str],
    *,
    message: str,
    session_id: str,
    model: str | None,
    caller: str,
    run_id: str | None = None,
) -> dict[str, Any]:
    existing = await _require_session_owner(session_id, identity)
    if existing and existing.get("status") in {"pending", "planning", "running"}:
        raise HTTPException(
            status_code=409,
            detail="A task is already active for this session; poll its state instead.",
        )
    body: dict[str, Any] = {
        "message": message,
        "session_id": session_id,
        "run_id": run_id or uuid.uuid4().hex,
        "subject_id": identity["subject_id"],
        "chat_id": session_id,
    }
    if model and model != DEFAULT_MODEL:
        body["model"] = model
    try:
        response = await _http().post(
            f"{AF_BASE_URL}/tasks",
            json=body,
            headers={CALLER_HEADER: caller},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    if response.status_code != 202:
        logger.warning("MAF submit failed: %s %s", response.status_code, response.text[:200])
        raise HTTPException(
            status_code=response.status_code,
            detail=_safe_json(response),
        )
    data = _safe_json(response)
    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="agent framework returned invalid task response")
    return data


async def _resume_task(
    identity: dict[str, str], session_id: str, user_input: str, caller: str
) -> dict[str, Any]:
    state = await _require_session_owner(session_id, identity)
    if state is None:
        raise HTTPException(status_code=404, detail="task not found")
    if state.get("status") != "paused":
        raise HTTPException(
            status_code=409,
            detail=f"Task is in status '{state.get('status')}' and is not paused.",
        )
    task_id = str(state.get("task_id") or "")
    if state.get("active") and task_id:
        path = f"/tasks/{task_id}/resume"
    else:
        path = f"/tasks/session/{session_id}/resume"
    try:
        response = await _http().post(
            f"{AF_BASE_URL}{path}",
            json={"user_input": user_input},
            headers={CALLER_HEADER: caller},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    if response.status_code not in {200, 202}:
        raise HTTPException(status_code=response.status_code, detail=_safe_json(response))
    data = _safe_json(response)
    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="agent framework returned invalid task response")
    return data


def _message_text(message: OpenAIMessage) -> str:
    if isinstance(message.content, str):
        return message.content
    if isinstance(message.content, list):
        return "\n".join(
            str(part.get("text", ""))
            for part in message.content
            if isinstance(part, dict)
            and part.get("type") in {None, "text", "input_text"}
        ).strip()
    return ""


def _litellm_headers() -> dict[str, str]:
    if not LITELLM_API_KEY:
        raise HTTPException(
            status_code=503, detail="direct model gateway is not configured"
        )
    return {"Authorization": f"Bearer {LITELLM_API_KEY}"}


async def _model_inventory() -> list[dict[str, Any]]:
    agent = {
        "id": DEFAULT_MODEL,
        "object": "model",
        "created": 0,
        "owned_by": "core-services",
        "mode": "agent",
    }
    if not LITELLM_API_KEY:
        return [agent]
    try:
        response = await _http().get(
            f"{LITELLM_BASE_URL}/models", headers=_litellm_headers()
        )
    except httpx.HTTPError as exc:
        logger.warning("LiteLLM model discovery failed: %s", exc)
        raise HTTPException(status_code=503, detail="model gateway unavailable") from exc
    if response.status_code != 200:
        raise HTTPException(
            status_code=502, detail="model gateway returned an invalid model inventory"
        )
    data = _safe_json(response)
    upstream = data.get("data") if isinstance(data, dict) else None
    if not isinstance(upstream, list):
        raise HTTPException(
            status_code=502, detail="model gateway returned an invalid model inventory"
        )
    models = [agent]
    seen = {DEFAULT_MODEL}
    for item in upstream:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        model_id = item["id"]
        if model_id in seen:
            continue
        seen.add(model_id)
        models.append(
            {
                **item,
                "mode": "model",
                "id": model_id,
            }
        )
    return models


def _attributed_litellm_payload(
    payload: dict[str, Any], identity: dict[str, str]
) -> dict[str, Any]:
    attributed = dict(payload)
    attributed.pop("session_id", None)
    attributed.pop("conversation_id", None)
    metadata = attributed.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    attributed["metadata"] = {
        **metadata,
        "core_services_subject": identity["subject_id"],
        "core_services_auth_source": identity["auth_source"],
    }
    attributed["user"] = identity["subject_id"]
    return attributed


async def _proxy_litellm_completion(
    payload: dict[str, Any], identity: dict[str, str]
) -> JSONResponse | StreamingResponse:
    if not LITELLM_API_KEY:
        raise HTTPException(
            status_code=503, detail="direct model gateway is not configured"
        )
    attributed = _attributed_litellm_payload(payload, identity)
    timeout = httpx.Timeout(COMPLETION_TIMEOUT_SECONDS, connect=5.0)
    if not attributed.get("stream"):
        try:
            response = await _http().post(
                f"{LITELLM_BASE_URL}/chat/completions",
                json=attributed,
                headers=_litellm_headers(),
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503, detail="model gateway unavailable"
            ) from exc
        if response.status_code in {401, 403}:
            logger.error(
                "LiteLLM rejected its internal client credential with status %s",
                response.status_code,
            )
            raise HTTPException(
                status_code=502, detail="model gateway authentication is unavailable"
            )
        return _upstream_response(response)

    stream_context = _http().stream(
        "POST",
        f"{LITELLM_BASE_URL}/chat/completions",
        json=attributed,
        headers=_litellm_headers(),
        timeout=timeout,
    )
    try:
        upstream = await stream_context.__aenter__()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503, detail="model gateway unavailable"
        ) from exc

    async def close_upstream() -> None:
        await stream_context.__aexit__(None, None, None)

    if upstream.status_code != 200:
        body = await upstream.aread()
        await close_upstream()
        if upstream.status_code in {401, 403}:
            logger.error(
                "LiteLLM rejected its internal client credential with status %s",
                upstream.status_code,
            )
            raise HTTPException(
                status_code=502, detail="model gateway authentication is unavailable"
            )
        try:
            content = json.loads(body)
        except ValueError:
            content = {"detail": body.decode("utf-8", errors="replace")[:500]}
        return JSONResponse(status_code=upstream.status_code, content=content)
    return StreamingResponse(
        upstream.aiter_bytes(),
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type", "text/event-stream"),
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        background=BackgroundTask(close_upstream),
    )


def _openai_message(req: OpenAIChatRequest) -> str:
    latest_index = -1
    latest = ""
    for index, message in reversed(list(enumerate(req.messages))):
        if message.role == "user":
            text = _message_text(message).strip()
            if text:
                if len(text) > 32000:
                    raise HTTPException(
                        status_code=422,
                        detail="user message must not exceed 32000 characters",
                    )
                latest_index = index
                latest = text
                break
    if latest:
        history: list[str] = []
        budget = 12000
        for message in reversed(req.messages[:latest_index]):
            text = _message_text(message).strip()
            if not text or message.role not in {"system", "developer", "user", "assistant"}:
                continue
            bounded = text[:4000]
            line = f"{message.role}: {bounded}"
            if len(line) > budget:
                continue
            history.append(line)
            budget -= len(line)
            if len(history) >= 6:
                break
        if history:
            return (
                "<client_history>\n"
                + "\n\n".join(reversed(history))
                + "\n</client_history>\n\n"
                + "<current_request>\n"
                + latest
                + "\n</current_request>"
            )
        return latest
    raise HTTPException(status_code=400, detail="messages must include a user message")


def _openai_session_id(
    req: OpenAIChatRequest, identity: dict[str, str], header_session_id: str | None
) -> str:
    candidates = (
        header_session_id,
        req.session_id,
        req.conversation_id,
        str((req.metadata or {}).get("session_id") or ""),
        str((req.metadata or {}).get("conversation_id") or ""),
    )
    for candidate in candidates:
        if candidate:
            return _validate_session_id(candidate)

    first_user = next(
        (_message_text(message).strip() for message in req.messages if message.role == "user"),
        "",
    )
    seed = "\0".join(
        (identity["subject_id"], req.model, str(req.user or ""), first_user)
    )
    return f"openai-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:20]}"


def _task_content(state: dict[str, Any]) -> str:
    status = str(state.get("status") or "")
    if status == "paused":
        question = str(state.get("pending_user_input") or state.get("last_event") or "")
        return question or "The task is paused and requires more user input."
    return str(
        state.get("response")
        or state.get("error")
        or state.get("verdict_summary")
        or state.get("last_event")
        or f"Task ended with status {status}."
    )


async def _wait_for_terminal(session_id: str, identity: dict[str, str]) -> dict[str, Any]:
    deadline = time.monotonic() + COMPLETION_TIMEOUT_SECONDS
    while True:
        state = await _require_session_owner(session_id, identity)
        if state is None:
            raise HTTPException(status_code=404, detail="submitted task was not found")
        if str(state.get("status")) in _TERMINAL_TASK_STATUSES:
            return state
        if time.monotonic() >= deadline:
            raise HTTPException(
                status_code=504,
                detail={
                    "error": "task_wait_timeout",
                    "message": "Task continues durably; poll /tasks/session/{session_id}.",
                    "session_id": session_id,
                    "last_status": state.get("status"),
                },
            )
        await asyncio.sleep(POLL_INTERVAL_SECONDS)


async def _start_openai_task(
    req: OpenAIChatRequest,
    identity: dict[str, str],
    session_id: str,
    caller: str,
) -> dict[str, Any]:
    message = _openai_message(req)
    state = await _fetch_task_session(session_id)
    if state is not None:
        owner = str(state.get("subject_id") or "")
        if not _identity_owns(owner, identity):
            raise HTTPException(status_code=404, detail="session not found")
        if state.get("status") == "paused":
            return await _resume_task(identity, session_id, message, caller)
        if state.get("status") in {"pending", "planning", "running"}:
            raise HTTPException(
                status_code=409,
                detail="A task is already active for this session; poll it before submitting another message.",
            )
    return await _submit_task(
        identity,
        message=message,
        session_id=session_id,
        model=req.model,
        caller=caller,
    )


def _openai_payload(state: dict[str, Any], model: str) -> dict[str, Any]:
    completion_id = f"chatcmpl-{state.get('task_id') or uuid.uuid4().hex}"
    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": _task_content(state)},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": int(state.get("tokens_used") or 0),
            "total_tokens": int(state.get("tokens_used") or 0),
        },
    }


def _sse_chunk(
    completion_id: str,
    model: str,
    *,
    content: str | None = None,
    finish_reason: str | None = None,
) -> str:
    delta: dict[str, Any] = {"role": "assistant"} if content is None else {"content": content}
    chunk = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return f"data: {json.dumps(chunk, separators=(',', ':'))}\n\n"


async def _completion_stream(
    state: dict[str, Any],
    identity: dict[str, str],
    session_id: str,
    model: str,
) -> AsyncIterator[str]:
    completion_id = f"chatcmpl-{state.get('task_id') or uuid.uuid4().hex}"
    yield _sse_chunk(completion_id, model)
    deadline = time.monotonic() + COMPLETION_TIMEOUT_SECONDS
    next_keepalive = time.monotonic() + 10.0
    try:
        while True:
            final = await _require_session_owner(session_id, identity)
            if final is None:
                raise HTTPException(
                    status_code=404, detail="submitted task was not found"
                )
            if str(final.get("status")) in _TERMINAL_TASK_STATUSES:
                break
            if time.monotonic() >= deadline:
                raise HTTPException(
                    status_code=504,
                    detail={
                        "error": "task_wait_timeout",
                        "message": "Task continues durably; poll its session state.",
                        "session_id": session_id,
                        "last_status": final.get("status"),
                    },
                )
            if time.monotonic() >= next_keepalive:
                yield ": keepalive\n\n"
                next_keepalive = time.monotonic() + 10.0
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
    except HTTPException as exc:
        final = {
            "task_id": state.get("task_id"),
            "status": "failed",
            "error": f"Core Services task error: {exc.detail}",
        }
    yield _sse_chunk(
        completion_id,
        model,
        content=_task_content(final),
        finish_reason="stop",
    )
    yield "data: [DONE]\n\n"


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "healthy",
        "service": "agent-api-edge",
        "auth_modes": {
            "static_api_keys": bool(STATIC_API_KEYS),
            "chatbot_database": True,
            "litellm_bearer": bool(LITELLM_API_KEY),
        },
        "direct_model_gateway": bool(LITELLM_API_KEY),
    }


@app.get("/v1/models")
async def openai_models(
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    await _authenticate(authorization)
    return {
        "object": "list",
        "data": await _model_inventory(),
    }


@app.post("/v1/chat/completions", response_model=None)
async def openai_chat_completions(
    req: OpenAIChatRequest,
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_agent_session_id: Annotated[str | None, Header()] = None,
    x_agent_api_caller: Annotated[str | None, Header()] = None,
) -> JSONResponse | StreamingResponse:
    identity = await _authenticate(authorization)
    caller = _caller_name(
        x_agent_api_caller, request.headers.get("user-agent", "")
    )
    if req.model != DEFAULT_MODEL:
        try:
            payload = await request.json()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid JSON body") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="JSON body must be an object")
        logger.info(
            "native model request caller=%s model=%s auth_source=%s",
            caller,
            req.model,
            identity["auth_source"],
        )
        return await _proxy_litellm_completion(payload, identity)
    session_id = _openai_session_id(req, identity, x_agent_session_id)
    submitted = await _start_openai_task(req, identity, session_id, caller)
    if req.stream:
        return StreamingResponse(
            _completion_stream(submitted, identity, session_id, req.model),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-Agent-Session-Id": session_id,
            },
        )
    final = await _wait_for_terminal(session_id, identity)
    return JSONResponse(
        content=_openai_payload(final, req.model),
        headers={"X-Agent-Session-Id": session_id},
    )


@app.get("/project-profiles")
async def project_profiles(
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    await _authenticate(authorization)
    try:
        response = await _http().get(f"{AF_BASE_URL}/project-profiles")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    return _upstream_response(response)


@app.post("/tasks", status_code=202)
async def submit_task(
    req: TaskRequest,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    identity = await _authenticate(authorization)
    session_id = _validate_session_id(req.session_id or f"edge-{uuid.uuid4().hex[:12]}")
    data = await _submit_task(
        identity,
        message=_compose_message(req),
        session_id=session_id,
        model=req.model,
        caller=req.caller,
        run_id=req.run_id,
    )
    logger.info(
        "task submitted caller=%s session=%s auth_source=%s",
        req.caller,
        session_id,
        identity["auth_source"],
    )
    data["caller"] = req.caller
    return JSONResponse(status_code=202, content=data)


@app.get("/tasks/session/{session_id}")
async def task_status(
    session_id: str,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    identity = await _authenticate(authorization)
    state = await _require_session_owner(session_id, identity)
    if state is None:
        raise HTTPException(status_code=404, detail="task not found")
    return JSONResponse(status_code=200, content=state)


@app.post("/tasks/session/{session_id}/resume")
async def resume_task(
    session_id: str,
    req: ResumeRequest,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    identity = await _authenticate(authorization)
    data = await _resume_task(identity, _validate_session_id(session_id), req.user_input, req.caller)
    logger.info("task resume caller=%s session=%s", req.caller, session_id)
    return JSONResponse(status_code=200, content=data)


@app.post("/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    identity = await _authenticate(authorization)
    await _require_task_owner(task_id, identity)
    try:
        response = await _http().post(f"{AF_BASE_URL}/tasks/{task_id}/cancel")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    return _upstream_response(response)


@app.get("/runs/{session_id}/progress")
async def run_progress(
    session_id: str,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    identity = await _authenticate(authorization)
    await _require_session_owner(session_id, identity)
    try:
        response = await _http().get(f"{AF_BASE_URL}/runs/{session_id}/progress")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="agent framework unavailable") from exc
    return _upstream_response(response)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=EDGE_PORT)
