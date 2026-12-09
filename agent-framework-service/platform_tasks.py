from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from agent_framework import Agent, AgentResponse, AgentSession

from context_manager import context_manager
from pipeline import (
    EVALUATOR_CONFIG,
    PLANNER_CONFIG,
    Plan,
    PlanStep,
    _extract_text,
    parse_verdict,
    run_planner_stage,
)
from session_store_client import RemoteSessionStore

logger = logging.getLogger(__name__)

PLATFORM_TASK_STATE_KEY = "_platform_task"
PLATFORM_TASK_HISTORY_KEY = "_platform_task_history"


def agent_task_session_id(session_id: str, correlation_id: str) -> str:
    digest = hashlib.sha256(
        f"{session_id}\0{correlation_id}".encode("utf-8")
    ).hexdigest()
    return f"agent-v1-{digest}"


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class PlatformTaskState:
    session_id: str
    platform_task_id: str
    correlation_id: str
    subject_id: str
    message: str
    plan: list[dict[str, Any]]
    model: str = ""
    status: str = "admitted"
    gateway_status: str = "queued"
    verdict: str | None = None
    verdict_summary: str | None = None
    response: str = ""
    error: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlatformTaskState":
        return cls(**data)


class TaskGatewayClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        actor_id: str = "agent-framework",
        timeout_seconds: float = 20,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.actor_id = actor_id
        self.timeout = timeout_seconds

    def _headers(self, subject_id: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "X-Actor-ID": self.actor_id,
            "X-Subject-ID": subject_id,
        }

    async def submit(
        self,
        *,
        subject_id: str,
        correlation_id: str,
        message: str,
        idempotency_key: str,
        session_id: str,
        chat_id: str,
        model: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "idempotency_key": idempotency_key,
            "task": {
                "request_id": correlation_id,
                "message": message,
                "workflow": "agent_v1",
                "session_id": session_id,
                "subject_id": subject_id,
                "chat_id": chat_id,
                "model": model,
            },
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.base_url}/v1/tasks",
                headers=self._headers(subject_id),
                json=payload,
            )
        response.raise_for_status()
        return response.json()

    async def get(self, *, subject_id: str, platform_task_id: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.get(
                f"{self.base_url}/v1/tasks/{platform_task_id}",
                headers=self._headers(subject_id),
            )
        response.raise_for_status()
        return response.json()

    async def trace(
        self, *, subject_id: str, platform_task_id: str
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.get(
                f"{self.base_url}/v1/tasks/{platform_task_id}/trace",
                headers=self._headers(subject_id),
            )
        response.raise_for_status()
        return response.json()

    async def submit_langgraph(
        self,
        *,
        subject_id: str,
        request_id: str,
        graph_name: str,
        message: str,
        chat_id: str,
        parent_run_id: str,
        parent_task_id: str,
    ) -> dict[str, Any]:
        payload = {
            "idempotency_key": f"langgraph:{request_id}",
            "task": {
                "request_id": request_id,
                "message": message,
                "workflow": "langgraph_v1",
                "graph_name": graph_name,
                "engine": "langgraph",
                "subject_id": subject_id,
                "chat_id": chat_id,
                "parent_run_id": parent_run_id,
                "parent_task_id": parent_task_id,
            },
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.base_url}/v1/tasks",
                headers=self._headers(subject_id),
                json=payload,
            )
        response.raise_for_status()
        return response.json()

    async def cancel(
        self, *, subject_id: str, platform_task_id: str
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.base_url}/v1/tasks/{platform_task_id}/cancel",
                headers=self._headers(subject_id),
            )
        response.raise_for_status()
        return response.json()


class PlatformTaskCoordinator:
    def __init__(
        self,
        *,
        gateway: TaskGatewayClient,
        session_store: RemoteSessionStore,
        planner_agent: Agent,
        evaluator_agent: Agent,
        trace_fn: Callable[..., None] | None = None,
    ) -> None:
        self.gateway = gateway
        self.session_store = session_store
        self.planner_agent = planner_agent
        self.evaluator_agent = evaluator_agent
        self.trace_fn = trace_fn
        self._locks: dict[str, asyncio.Lock] = {}

    async def submit(
        self,
        *,
        message: str,
        subject_id: str,
        session_id: str,
        correlation_id: str,
        model: str | None = None,
    ) -> PlatformTaskState:
        session = await self.session_store.get(session_id)
        if session is None:
            session = AgentSession(session_id=session_id)
        existing = session.state.get(PLATFORM_TASK_STATE_KEY)
        prior_context = ""
        if isinstance(existing, dict):
            state = PlatformTaskState.from_dict(existing)
            if state.status not in {"failed", "partial", "verified"}:
                return state
            history = session.state.setdefault(PLATFORM_TASK_HISTORY_KEY, [])
            if isinstance(history, list):
                history.append(
                    {
                        "correlation_id": state.correlation_id,
                        "message": state.message,
                        "verdict": state.verdict,
                        "response": state.response[:4000],
                    }
                )
                del history[:-10]
                prior_context = json.dumps(history[-3:], separators=(",", ":"))

        plan = await self._author_plan(message, session_id, prior_context)
        gateway_result = await self.gateway.submit(
            subject_id=subject_id,
            correlation_id=correlation_id,
            message=message,
            idempotency_key=f"{session_id}:{correlation_id}",
            session_id=agent_task_session_id(session_id, correlation_id),
            chat_id=session_id,
            model=model,
        )
        state = PlatformTaskState(
            session_id=session_id,
            platform_task_id=str(gateway_result["platform_task_id"]),
            correlation_id=correlation_id,
            subject_id=subject_id,
            message=message,
            plan=[asdict(step) for step in plan.steps],
            model=model or "",
            gateway_status=str(gateway_result["status"]),
        )
        session.state[PLATFORM_TASK_STATE_KEY] = state.to_dict()
        await self.session_store.set(session_id, session)
        self._trace(state, "platform_task_authored", steps=len(state.plan))
        return state

    async def poll(self, session_id: str) -> PlatformTaskState:
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            session = await self.session_store.get(session_id)
            if session is None:
                raise LookupError(f"Session {session_id} was not found.")
            data = session.state.get(PLATFORM_TASK_STATE_KEY)
            if not isinstance(data, dict):
                raise LookupError(f"Session {session_id} has no platform task.")
            state = PlatformTaskState.from_dict(data)
            if state.status in {"failed", "partial", "verified"}:
                return state

            gateway_view = await self.gateway.get(
                subject_id=state.subject_id,
                platform_task_id=state.platform_task_id,
            )
            state.gateway_status = str(gateway_view["status"])
            if state.gateway_status in {"queued", "running"}:
                state.status = "executing"
            elif state.gateway_status in {"failed", "cancelled"}:
                state.status = "failed"
                state.error = str(gateway_view.get("error") or state.gateway_status)
            elif state.gateway_status == "completed":
                output = gateway_view.get("output")
                if not isinstance(output, dict) or output.get("workflow") != "agent_v1":
                    state.status = "failed"
                    state.error = "Gateway returned no agent_v1 execution evidence."
                else:
                    state.verdict = str(output.get("verdict") or "PARTIAL").upper()
                    state.verdict_summary = str(output.get("verdict_summary") or "")
                    state.response = str(output.get("response") or state.verdict_summary)
                    state.status = {
                        "PASS": "verified",
                        "PARTIAL": "partial",
                        "FAIL": "failed",
                    }.get(state.verdict, "partial")
                    self._trace(
                        state,
                        "platform_task_evaluated",
                        verdict=state.verdict,
                        authoritative_source="agent_v1",
                    )

            state.updated_at = utc_now()
            session.state[PLATFORM_TASK_STATE_KEY] = state.to_dict()
            await self.session_store.set(session_id, session)
            return state

    async def _author_plan(
        self,
        message: str,
        session_id: str,
        prior_context: str = "",
    ) -> Plan:
        return Plan(
            steps=[
                PlanStep(
                    step=1,
                    title="Supervise Agent Framework execution",
                    detail=(
                        "Hatchet supervises the durable Microsoft Agent Framework task for "
                        "the complete user request and projects its final evaluator evidence."
                    ),
                    tools=[],
                )
            ],
            raw_text="",
        )

    async def _evaluate(self, state: PlatformTaskState, trace: dict[str, Any]) -> None:
        evaluator_session = AgentSession(
            session_id=f"{state.session_id}:platform-evaluator"
        )
        context_manager.prepare_session(
            evaluator_session.session_id,
            evaluator_session,
            context_window_tokens=EVALUATOR_CONFIG.context_window_tokens,
        )
        plan_text = "\n".join(
            f"{step['step']}. {step['title']}: {step['detail']}"
            for step in state.plan
        )
        evaluator_input = (
            f"## Original Request\n{state.message}\n\n"
            f"## Authored Plan\n{plan_text}\n\n"
            f"## Durable Execution Evidence\n"
            f"{json.dumps(trace, default=str, separators=(',', ':'))[:24000]}\n\n"
            "Evaluate only the supplied evidence against the request and plan. "
            "Return a concise summary and a final line VERDICT: PASS, PARTIAL, or FAIL."
        )
        try:
            async with asyncio.timeout(EVALUATOR_CONFIG.max_seconds):
                result: AgentResponse = await self.evaluator_agent.run(
                    evaluator_input,
                    session=evaluator_session,
                )
            state.verdict, state.verdict_summary = parse_verdict(_extract_text(result))
        except Exception as error:
            state.verdict = "PARTIAL"
            state.verdict_summary = f"Evaluator failed: {str(error)[:200]}"
        state.status = {
            "PASS": "verified",
            "PARTIAL": "partial",
            "FAIL": "failed",
        }.get(state.verdict or "", "partial")
        state.response = state.verdict_summary or "Evaluation completed."
        self._trace(state, "platform_task_evaluated", verdict=state.verdict)

    def _trace(self, state: PlatformTaskState, event: str, **data: Any) -> None:
        if self.trace_fn:
            self.trace_fn(
                state.correlation_id,
                state.session_id,
                event,
                platform_task_id=state.platform_task_id,
                **data,
            )


def load_gateway_token() -> str:
    token_file = os.environ.get("TASK_GATEWAY_TOKEN_FILE", "")
    if token_file:
        return Path(token_file).read_text(encoding="utf-8").strip()
    return os.environ.get("TASK_GATEWAY_SERVICE_TOKEN", "").strip()