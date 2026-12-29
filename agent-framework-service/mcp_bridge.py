"""MCP tools that bridge clients to the agent-framework-service.

Run with ``python mcp_bridge.py`` for stdio, or use ``mcp_http_bridge.py`` for
authenticated streamable HTTP. Both transports expose the same three tools:

- **agent_chat** – send a message to the harness (multi-turn via session_id).
- **agent_diagnostics** – return the live operational snapshot.
- **agent_new_session** – start a fresh conversation, returning its session_id.
"""

from __future__ import annotations

import json
import os

import httpx
from mcp.server.fastmcp import FastMCP

AF_BASE = os.environ.get("AF_BASE_URL", "http://127.0.0.1:8000")
TIMEOUT = float(os.environ.get("AF_TIMEOUT", "540"))

mcp = FastMCP(
    "agent-framework",
    instructions="Bridge to the local agent-framework-service harness (LiteLLM + MCP).",
)


def _url(path: str) -> str:
    return f"{AF_BASE.rstrip('/')}{path}"


def _validated_harness_status(value: object) -> str:
    """Validate the harness response `status` field.

    The Agent Framework chat contract uses its pipeline/task statuses rather
    than a generic success/error pair. Accept case/whitespace variants and
    normalize them so stale or malformed upstream responses remain explicit.
    """
    status = "" if value is None else str(value)
    status = status.strip().lower()
    if status not in {"completed", "incomplete", "failed"}:
        raise ValueError(
            "Invalid harness response.status; expected one of "
            "{'completed','incomplete','failed'} (case-insensitive). "
            f"Got: {value!r}"
        )
    return status


def _mcp_error(error_type: str, message: str, **fields: object) -> str:
    """Return transport/tool failures as visible structured MCP content."""
    return json.dumps(
        {
            "error": True,
            "error_type": error_type,
            "message": message,
            **fields,
        },
        indent=2,
    )


@mcp.tool()
async def agent_chat(message: str, session_id: str = "", model: str = "") -> str:
    """Send a message to the agent-framework harness.

    Args:
        message: The user message to send.
        session_id: Optional session ID to continue a previous conversation.
                    Omit or pass empty string to start a new session.
        model: Optional LiteLLM model ID override for this run.

    Returns:
        The agent's response text, prefixed with the session ID, model, and
        completion status for follow-ups.
    """
    body: dict = {"message": message}
    if session_id:
        body["session_id"] = session_id
    if model:
        body["model"] = model

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            resp = await client.post(_url("/chat"), json=body)
        if not resp.is_success:
            try:
                detail = resp.json()
            except ValueError:
                detail = resp.text[:1000]
            return _mcp_error(
                "HarnessHTTPError",
                f"Agent Framework returned HTTP {resp.status_code}.",
                http_status=resp.status_code,
                detail=detail,
            )
        data = resp.json()
    except httpx.TimeoutException as exc:
        return _mcp_error(
            "HarnessTimeout",
            f"Agent Framework did not respond within {TIMEOUT:g} seconds.",
            retryable=True,
            detail=str(exc),
        )
    except httpx.RequestError as exc:
        return _mcp_error(
            "HarnessUnavailable",
            "Agent Framework could not be reached.",
            retryable=True,
            detail=f"{type(exc).__name__}: {exc}",
        )
    except (TypeError, ValueError) as exc:
        return _mcp_error(
            "InvalidHarnessResponse",
            "Agent Framework returned a response that could not be decoded.",
            detail=str(exc),
        )
    if not isinstance(data, dict):
        return _mcp_error(
            "InvalidHarnessResponse",
            "Agent Framework returned a non-object response.",
            detail=repr(data)[:1000],
        )

    sid = data.get("session_id", "")
    used_model = data.get("model", "unknown")
    try:
        status = _validated_harness_status(data.get("status"))
    except ValueError as exc:
        return _mcp_error(
            "InvalidHarnessStatus",
            str(exc),
            session_id=sid,
            model=used_model,
            received_status=data.get("status"),
            response=data.get("response", ""),
        )
    text = data.get("response", "")
    return f"[session: {sid} | model: {used_model} | status: {status}]\n\n{text}"


@mcp.tool()
async def agent_diagnostics() -> str:
    """Return the live operational snapshot from agent-framework-service.

    Includes dependency health (LiteLLM), MCP runtime status,
    harness agent roles, and recent issues.
    """
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(_url("/diagnostics"))
        resp.raise_for_status()
    return json.dumps(resp.json(), indent=2)


@mcp.tool()
async def agent_new_session() -> str:
    """Start a fresh agent-framework session.

    Sends a minimal probe message to create a new session and returns
    the session ID so subsequent agent_chat calls can continue it.
    """
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp = await client.post(
            _url("/chat"),
            json={"message": "Hello, start a new session."},
        )
        resp.raise_for_status()
        data = resp.json()

    return f"New session created: {data.get('session_id', 'unknown')}"


@mcp.tool()
async def agent_task_submit(message: str, session_id: str = "", model: str = "") -> str:
    """Submit a long-running task to the agent-framework harness.

    Returns immediately with a task id (the harness runs it in the background).
    Poll agent_task_status for progress. Prefer this over agent_chat for work
    that may run longer than a couple of minutes, so the caller is not blocked.

    Args:
        message: The task description / request to execute.
        session_id: Optional session ID to continue a previous conversation.
        model: Optional LiteLLM model ID override.

    Returns:
        The task id and session id to poll with agent_task_status.
    """
    body: dict = {"message": message}
    if session_id:
        body["session_id"] = session_id
    if model:
        body["model"] = model

    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(_url("/tasks"), json=body)
        resp.raise_for_status()
        data = resp.json()

    return (
        f"Task submitted: task_id={data.get('task_id')} "
        f"session_id={data.get('session_id')} status={data.get('status')}. "
        f"Poll agent_task_status with session_id={data.get('session_id')}."
    )


@mcp.tool()
async def agent_task_status(session_id: str) -> str:
    """Poll the status of a long-running task by its session id.

    Args:
        session_id: The session id returned by agent_task_submit.

    Returns:
        Status, progress, step breakdown, verdict, and the final response text.
    """
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(_url(f"/tasks/session/{session_id}"))
        if resp.status_code == 404:
            return "No task found for this session_id."
        resp.raise_for_status()
        d = resp.json()

    steps = d.get("step_status", {}).get("steps", [])
    step_lines = "\n".join(
        f"  - step {s.get('step')}: {s.get('title')} [{s.get('status')}]" for s in steps
    )
    return (
        f"task_id={d.get('task_id')} status={d.get('status')} "
        f"progress={d.get('progress_pct')}% step={d.get('current_step')}/{d.get('total_steps')}\n"
        f"last_event={d.get('last_event')}\nverdict={d.get('verdict')}\n"
        f"active={d.get('active')}\n"
        f"steps:\n{step_lines}\n\n"
        f"response:\n{d.get('response', '')}"
    )


@mcp.tool()
async def agent_task_resume(session_id: str, user_input: str = "") -> str:
    """Resume or steer a paused/running task, optionally injecting user input.

    Finds the active task for the session and resumes it. Any user_input is
    injected into the task's next step as guidance.

    Args:
        session_id: The session id of the task.
        user_input: Optional guidance to inject before the next step.

    Returns:
        The new status, or a message explaining why it could not resume.
    """
    async with httpx.AsyncClient(timeout=30) as client:
        look = await client.get(_url(f"/tasks/session/{session_id}"))
        if look.status_code == 404:
            return "No task found for this session_id."
        look.raise_for_status()
        task_id = look.json().get("task_id")
        resp = await client.post(
            _url(f"/tasks/{task_id}/resume"), json={"user_input": user_input or None}
        )
        if resp.status_code in (404, 409):
            return f"Cannot resume now: {resp.json()}"
        resp.raise_for_status()
        return f"Resume requested. {resp.json().get('message', '')}"


@mcp.tool()
async def agent_task_cancel(session_id: str) -> str:
    """Cancel a running/paused task for a session.

    Args:
        session_id: The session id of the task to cancel.

    Returns:
        Confirmation that cancellation was requested.
    """
    async with httpx.AsyncClient(timeout=30) as client:
        look = await client.get(_url(f"/tasks/session/{session_id}"))
        if look.status_code == 404:
            return "No task found for this session_id."
        look.raise_for_status()
        task_id = look.json().get("task_id")
        resp = await client.post(_url(f"/tasks/{task_id}/cancel"))
        if resp.status_code == 404:
            return "Task is not active in the service (already finished or restarted)."
        resp.raise_for_status()
        return f"Cancel requested for task {task_id}."


if __name__ == "__main__":
    mcp.run(transport="stdio")
