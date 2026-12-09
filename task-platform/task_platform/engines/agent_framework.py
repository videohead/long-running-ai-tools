from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from os import environ
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from task_platform.contracts import SmokeTaskInput, SmokeTaskOutput
from task_platform.observability import TimelineRecorder

TERMINAL_STATUSES = {"cancelled", "completed", "failed", "paused", "timeout"}


@dataclass
class AgentFrameworkClient:
    base_url: str = environ.get("AGENT_FRAMEWORK_URL", "http://127.0.0.1:8000")
    poll_interval_seconds: float = float(
        environ.get("AGENT_FRAMEWORK_POLL_INTERVAL_SECONDS", "2")
    )
    request_timeout_seconds: float = float(
        environ.get("AGENT_FRAMEWORK_REQUEST_TIMEOUT_SECONDS", "30")
    )

    def _token(self) -> str:
        token_file = environ.get("AGENT_FRAMEWORK_TOKEN_FILE", "")
        if token_file:
            return Path(token_file).read_text(encoding="utf-8").strip()
        return environ.get("TASK_GATEWAY_SERVICE_TOKEN", "").strip()

    async def execute(self, task: SmokeTaskInput) -> SmokeTaskOutput:
        if task.workflow != "agent_v1" or task.session_id is None:
            raise ValueError("AgentFrameworkClient only executes agent_v1 tasks")

        timeline = TimelineRecorder(task.request_id)
        submit_started = timeline.started("agent_framework.submit")
        submitted = await self._request(
            "POST",
            "/tasks",
            {
                "message": task.message,
                "model": task.model,
                "run_id": task.request_id,
                "session_id": task.session_id,
                "subject_id": task.subject_id,
                "chat_id": task.chat_id,
                "workflow": "agent_v1",
            },
            subject_id=task.subject_id,
        )
        agent_task_id = str(submitted["task_id"])
        timeline.finished("agent_framework.submit", submit_started)
        poll_started = timeline.started("agent_framework.execute")
        try:
            while True:
                state = await self._request(
                    "GET", f"/tasks/session/{task.session_id}"
                )
                status = str(state.get("status", ""))
                if status in TERMINAL_STATUSES:
                    break
                await asyncio.sleep(self.poll_interval_seconds)
        except asyncio.CancelledError:
            await self._cancel(agent_task_id)
            raise

        timeline.finished(
            "agent_framework.execute",
            poll_started,
            failed=status != "completed",
            detail=status,
        )
        if status != "completed":
            detail = state.get("error") or state.get("last_event") or status
            raise RuntimeError(f"Agent Framework task {status}: {detail}")
        return SmokeTaskOutput(
            request_id=task.request_id,
            workflow="agent_v1",
            engine="agent-framework",
            agent_task_id=agent_task_id,
            agent_status=status,
            verdict=state.get("verdict"),
            verdict_summary=state.get("verdict_summary"),
            response=str(state.get("response") or ""),
            trace=timeline.trace(),
        )

    async def _cancel(self, task_id: str) -> None:
        try:
            await self._request("POST", f"/tasks/{task_id}/cancel", {})
        except (ConnectionError, RuntimeError):
            return

    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        subject_id: str | None = None,
    ) -> dict[str, object]:
        def send() -> dict[str, object]:
            body = None if payload is None else json.dumps(payload).encode("utf-8")
            headers = {"Content-Type": "application/json"}
            if subject_id is not None:
                headers.update(
                    Authorization=f"Bearer {self._token()}",
                    **{"X-Subject-ID": subject_id},
                )
            request = Request(
                f"{self.base_url.rstrip('/')}{path}",
                data=body,
                headers=headers,
                method=method,
            )
            try:
                with urlopen(request, timeout=self.request_timeout_seconds) as response:
                    parsed = json.load(response)
            except (HTTPError, URLError, TimeoutError, OSError) as error:
                raise ConnectionError(
                    f"Agent Framework request failed: {method} {path}"
                ) from error
            if not isinstance(parsed, dict):
                raise RuntimeError("Agent Framework returned a non-object response")
            return parsed

        return await asyncio.to_thread(send)