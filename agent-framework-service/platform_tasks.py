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


def _platform_failure_summary(error: object) -> str:
    text = str(error or "").strip()
    marker = "task_platform_failure="
    marker_index = text.rfind(marker)
    if marker_index >= 0:
        encoded = text[marker_index + len(marker):].splitlines()[0]
        try:
            payload = json.loads(encoded)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict):
            summary = str(payload.get("summary") or "").strip()
            code = str(payload.get("code") or "").strip()
            retryable = payload.get("retryable") is True
            ambiguity = payload.get("outcome_ambiguous") is True
            guidance = (
                "Safe to retry."
                if retryable and not ambiguity
                else "Review partial changes before retrying."
                if ambiguity
                else "Retry only after correcting the reported cause."
            )
            details = " · ".join(value for value in (code, guidance) if value)
            return f"{summary}{' (' + details + ')' if details else ''}".strip()
    first_line = text.splitlines()[0] if text else "Platform execution failed."
    return first_line[:1000]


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
    # Live progress mirrored from the underlying task_runner TaskState while
    # the gateway reports queued/running, so the user sees real sub-steps and
    # a time estimate instead of only the gateway's flat admitted/executing
    # status. Populated by PlatformTaskCoordinator.poll() when a
    # task_state_lookup is configured; stays at its default otherwise
    # (backward compatible with older persisted sessions and tests).
    step_status: dict[str, Any] = field(default_factory=dict)
    progress_pct: int = 0
    eta_seconds: float | None = None
    history: list[str] = field(default_factory=list)
    token_usage: dict[str, int] = field(default_factory=dict)
    model_calls: int = 0
    # What the generator actually did (tool calls per step, failures),
    # mirrored from the underlying task_runner TaskState by
    # _enrich_with_live_progress. Each entry: {"step": int, "tool": str,
    # "error": bool}. Empty on older persisted states (from_dict tolerates
    # the missing key).
    tool_activity: list[dict[str, Any]] = field(default_factory=list)
    # Per-call run ledger mirrored from task_runner TaskState.call_ledger:
    # {seq, kind: tool|model, name, step, ms, error, tokens}. The traceable
    # per-call account (latency + tokens) that makes stalls/slow tools and
    # per-stage token cost measurable. Empty on older persisted states.
    call_ledger: list[dict[str, Any]] = field(default_factory=list)
    # The generator's live narration: the most recent text-delta fragments of
    # the currently-running step, mirrored from the underlying task_runner
    # TaskState.narration by _enrich_with_live_progress. This is the
    # "thinking out loud" signal the durable path lacked -- a stream of short
    # fragments the chatbot card can render incrementally, like normal chat,
    # instead of a static step title for minutes. Empty on older persisted
    # states and while no step is running.
    narration: list[str] = field(default_factory=list)
    # Model throughput sampled from LiteLLM's daily-activity API while the
    # gateway reports queued/running: {"tokens_per_s": float|None,
    # "model": str, "source": "delta"|"window"}. The delta source is the
    # rate over the recent poll window (reflects current activity); window
    # is the day-to-date aggregate fallback. None when LiteLLM is
    # unreachable or has no data for the model, so the chatbot card can show
    # a real tok/s instead of only a silence hint. Works for local AND
    # remote models (supersedes the basalt-only /status probe).
    runner_status: dict[str, Any] | None = None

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
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            detail = response.text.strip()[:1000]
            raise httpx.HTTPStatusError(
                f"Task gateway returned HTTP {response.status_code}: {detail}",
                request=exc.request,
                response=exc.response,
            ) from exc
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
        project_id: str | None = None,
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
                "retrieval_scopes": (
                    [{"type": "project", "id": project_id}]
                    if project_id
                    else []
                ),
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


class LiteLLMActivityClient:
    """Reads per-model token throughput from LiteLLM's daily-activity API.

    ``GET /user/daily/activity?start_date=...&end_date=...&model=<model>``
    returns day-to-date aggregates: ``completion_tokens``,
    ``total_response_time_ms``, and ``timed_requests``. Dividing completion
    tokens by the timed window gives a real aggregate throughput (tokens per
    second) that works for EVERY model routed through LiteLLM -- local
    basalt, TensorFold, and remote providers alike -- superseding the
    basalt-only ``/status`` probe this replaces.

    The API is a post-hoc aggregate (it updates when a request completes),
    not a live gauge. To reflect *recent* activity rather than the whole
    day, callers sample it on each poll and diff against the previous
    sample (see PlatformTaskCoordinator._sample_model_throughput): the delta
    over the poll window is the meaningful "what is happening now" rate,
    falling back to the window aggregate when no request completed in the
    delta window.

    Best-effort by contract: any non-200, unparseable, or unreachable
    response yields None and the poll proceeds without a rate.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_seconds: float = 3.0,
    ) -> None:
        # Accept a full OpenAI-style ".../v1" base or a bare host URL;
        # /user/daily/activity lives at the proxy root.
        self.base_url = base_url.rstrip("/").removesuffix("/v1").rstrip("/")
        self.api_key = api_key
        self.timeout = timeout_seconds

    @staticmethod
    def _today() -> str:
        from datetime import UTC, datetime

        return datetime.now(UTC).date().isoformat()

    async def fetch(self, model: str) -> dict[str, Any] | None:
        """Return this model's day-to-date activity aggregates, or None."""
        if not model:
            return None
        day = self._today()
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(
                    f"{self.base_url}/user/daily/activity",
                    params={
                        "start_date": day,
                        "end_date": day,
                        "model": model,
                    },
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return None
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list) or not results:
            return None
        metrics = results[0].get("metrics")
        return metrics if isinstance(metrics, dict) else None

    async def fetch_recent_rate(
        self, model: str, *, window_seconds: int = 300
    ) -> float | None:
        """Tokens/sec over the last ``window_seconds`` for ``model``.

        Uses ``GET /spend/logs/v2`` (per-request logs, filterable by a tight
        start/end window and model) rather than the day-to-date daily
        aggregate: this reflects what the model did RECENTLY regardless of
        poll timing, which is exactly the "is it generating right now" signal
        the stall hint needs. Sums completion_tokens across the window's rows
        and divides by the window's wall-clock duration.

        Returns None when there are no logged requests in the window (the
        model was idle, or LiteLLM is unreachable) so the caller can fall
        back to the daily aggregate.
        """
        if not model:
            return None
        from datetime import UTC, datetime, timedelta

        now = datetime.now(UTC)
        start = now - timedelta(seconds=window_seconds)
        fmt = "%Y-%m-%d %H:%M:%S"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(
                    f"{self.base_url}/spend/logs/v2",
                    params={
                        "start_date": start.strftime(fmt),
                        "end_date": now.strftime(fmt),
                        "model": model,
                        "page": 1,
                        "page_size": 1000,
                    },
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return None
        rows = payload if isinstance(payload, list) else None
        if rows is None and isinstance(payload, dict):
            rows = payload.get("data") or payload.get("values")
        if not isinstance(rows, list) or not rows:
            return None
        completion_tokens = 0
        for row in rows:
            if isinstance(row, dict):
                value = row.get("completion_tokens")
                if isinstance(value, (int, float)):
                    completion_tokens += value
        if completion_tokens <= 0:
            return None
        # Divide by the ACTUAL span of logged requests, not the full window,
        # so a burst at the start of a 5-minute window isn't diluted across
        # the idle tail. Fall back to the window if timestamps are missing.
        earliest: datetime | None = None
        latest: datetime | None = None
        for row in rows:
            if not isinstance(row, dict):
                continue
            for field, bucket in (("startTime", "start"), ("endTime", "end")):
                raw = row.get(field)
                if not isinstance(raw, str):
                    continue
                try:
                    moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if bucket == "start":
                    earliest = moment if earliest is None else min(earliest, moment)
                else:
                    latest = moment if latest is None else max(latest, moment)
        if earliest is not None and latest is not None:
            span_seconds = (latest - earliest).total_seconds()
        else:
            span_seconds = window_seconds
        if span_seconds <= 0:
            return None
        return completion_tokens / span_seconds


class PlatformTaskCoordinator:
    def __init__(
        self,
        *,
        gateway: TaskGatewayClient,
        session_store: RemoteSessionStore,
        planner_agent: Agent,
        evaluator_agent: Agent,
        trace_fn: Callable[..., None] | None = None,
        task_state_lookup: Callable[[str], Awaitable[Any]] | None = None,
        default_step_seconds: float = 600.0,
        activity_client: LiteLLMActivityClient | None = None,
        throughput_observer: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.gateway = gateway
        self.session_store = session_store
        self.planner_agent = planner_agent
        self.evaluator_agent = evaluator_agent
        self.trace_fn = trace_fn
        # Optional callback (injected by app.py) that looks up the live
        # task_runner TaskState for a session_id -- kept as a plain callable
        # rather than an import so this module stays decoupled from app.py's
        # in-process task registry/session wiring. None disables enrichment
        # (e.g. in unit tests that don't exercise the real task_runner).
        self.task_state_lookup = task_state_lookup
        self.default_step_seconds = default_step_seconds
        # Optional LiteLLM daily-activity probe for per-model throughput.
        # None disables rate sampling (e.g. unit tests, or deployments
        # without a reachable LiteLLM master key).
        self.activity_client = activity_client
        # Optional callback(model, sample) invoked with each throughput
        # sample so app.py can cache the latest per-model rate for the
        # /diagnostics health screen. Best-effort; never raises into the poll.
        self.throughput_observer = throughput_observer
        # Previous activity sample per "model" key, used to compute the
        # delta over the poll window: {"completion_tokens": int,
        # "total_response_time_ms": int, "timed_requests": int}. Keyed by
        # (session_id, model) so concurrent tasks on the same model don't
        # clobber each other's baseline.
        self._activity_baseline: dict[tuple[str, str], dict[str, int]] = {}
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
            if state.status not in {"failed", "partial", "verified", "cancelled"}:
                # Don't trust a cached non-terminal snapshot blindly: it was
                # only ever updated by the chatbot's own polling loop, and
                # that loop dies (connection reset, browser closed, harness
                # restart) without ever persisting the gateway's real
                # outcome. Re-check the gateway here so a session whose
                # last-known state is a frozen "executing" snapshot
                # self-heals on the next delegation attempt instead of
                # silently returning that same stale state forever.
                refreshed = await self.poll(session_id)
                if refreshed.status not in {
                    "failed",
                    "partial",
                    "verified",
                    "cancelled",
                }:
                    return refreshed
                # The gateway has since resolved; re-fetch the session poll()
                # just persisted so the history/replan logic below operates
                # on current truth instead of the pre-poll local copy.
                session = await self.session_store.get(session_id)
                if session is None:
                    session = AgentSession(session_id=session_id)
                existing = session.state.get(PLATFORM_TASK_STATE_KEY)
                state = PlatformTaskState.from_dict(existing) if isinstance(existing, dict) else refreshed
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
            if state.status in {"failed", "partial", "verified", "cancelled"}:
                return state

            gateway_view = await self.gateway.get(
                subject_id=state.subject_id,
                platform_task_id=state.platform_task_id,
            )
            state.gateway_status = str(gateway_view["status"])
            if state.gateway_status in {"queued", "running"}:
                state.status = "executing"
                await self._enrich_with_live_progress(state)
            elif state.gateway_status == "cancelled":
                # A user-requested abort (or a supervising workflow cancel)
                # is not an execution failure: keep it distinct so the card
                # and the final report do not read "failed".
                state.status = "cancelled"
                state.error = state.error or "Task was cancelled."
            elif state.gateway_status == "failed":
                state.status = "failed"
                state.error = _platform_failure_summary(
                    gateway_view.get("error") or state.gateway_status
                )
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

            # Terminal state: drop the activity baseline so it doesn't leak
            # across the coordinator's lifetime (one entry per live session).
            if state.status in {"failed", "partial", "verified", "cancelled"}:
                self._activity_baseline.pop((state.session_id, state.model or ""), None)
                state.runner_status = None

            state.updated_at = utc_now()
            session.state[PLATFORM_TASK_STATE_KEY] = state.to_dict()
            await self.session_store.set(session_id, session)
            return state

    async def _enrich_with_live_progress(self, state: PlatformTaskState) -> None:
        """Copy real sub-step progress from the underlying task_runner task.

        While the gateway reports only a flat queued/running status, the
        actual work is a task_runner TaskState (see task_runner.py) keyed by
        ``agent_task_session_id``. Surfacing its step_status/history/progress
        lets the user see which concrete step is running and roughly how much
        longer it should take, instead of a single static line for the whole
        run. Best-effort: any lookup failure leaves the gateway-only status
        in place rather than failing the poll.
        """
        if self.task_state_lookup is None:
            return
        inner_session_id = agent_task_session_id(state.session_id, state.correlation_id)
        try:
            inner = await self.task_state_lookup(inner_session_id)
        except Exception:  # noqa: BLE001 - progress enrichment must not fail the poll
            return
        if inner is None:
            return
        step_status = inner.step_status()
        state.step_status = step_status
        state.progress_pct = inner.progress_pct
        state.history = inner.history[-20:]
        if getattr(inner, "status", None) == "paused":
            state.status = "paused"
            state.error = getattr(inner, "error", None)
        else:
            state.error = None
        state.token_usage = inner.token_usage
        state.model_calls = inner.model_calls
        # Mirror live tool activity so the chatbot's delegation card can show
        # what the run is actually doing (which tools, how many, any failures)
        # instead of only step titles and elapsed time.
        state.tool_activity = list(getattr(inner, "tool_activity", []) or [])[-60:]
        # Mirror the per-call run ledger (latency + tokens per call) so the
        # polling endpoints and chatbot card can surface per-call timing and
        # token cost, making stalls and slow tools measurable.
        state.call_ledger = list(getattr(inner, "call_ledger", []) or [])[-120:]
        # Mirror the generator's live narration (streamed text fragments of
        # the running step) so the card can show "thinking out loud" progress
        # instead of a static title for minutes.
        state.narration = list(getattr(inner, "narration", []) or [])[-40:]
        # Sample the local runner's live decode rate while the task runs, so
        # a long step that looks silent still shows "generating at N tok/s"
        # (healthy) versus nothing at all (possibly stalled).
        await self._sample_runner_status(state)
        total_steps = step_status.get("total_steps") or 0
        # BUG FIXED: this previously used `current_step` (the step number the
        # runner is CURRENTLY executing, set the instant that step starts --
        # see task_runner.py's `task.current_step = step.step` right before
        # `_execute_step`). That undercounts remaining work by exactly one
        # for whatever step is in flight: a single-step task's eta_seconds
        # collapsed to 0.0 the moment step 1 started, well before it
        # actually finished, and `completed` -- the count of steps the
        # runner has verifiably finished (step_status()'s own tally) -- is
        # the correct basis for "how much work is left".
        completed = step_status.get("completed") or 0
        remaining = max(total_steps - completed, 0)
        completed_durations = [
            s["duration_s"]
            for s in step_status.get("steps", [])
            if isinstance(s.get("duration_s"), (int, float))
        ]
        if not remaining:
            state.eta_seconds = 0.0
        else:
            avg_step_seconds = (
                sum(completed_durations) / len(completed_durations)
                if completed_durations
                else self.default_step_seconds
            )
            state.eta_seconds = round(avg_step_seconds * remaining, 1)

    async def _sample_runner_status(self, state: PlatformTaskState) -> None:
        """Sample the task model's throughput from LiteLLM into runner_status.

        Source: LiteLLM, which supersedes the basalt-only /status probe --
        it works for every model routed through the proxy (local basalt,
        TensorFold, remote providers), not just the one local runner. Three
        sources, in order of preference:

        1. "recent" -- /spend/logs/v2 over the last few minutes: the true
           "what is the model doing right now" rate, independent of poll
           timing. This is the primary signal for stall detection.
        2. "delta" -- day-to-date daily-activity counters diffed against
           this (session, model)'s previous sample: recent activity when the
           spend-log window happens to be empty (e.g. a long tool call just
           finished and no NEW request has completed yet).
        3. "window" -- the day-to-date aggregate throughput, as a last
           resort so the card still shows a meaningful number.

        Best-effort: a missing client, unreachable LiteLLM, or no data for
        the model leaves runner_status None rather than failing the poll.
        """
        state.runner_status = None
        if self.activity_client is None:
            return
        model = state.model or ""
        if not model:
            return

        tokens_per_s: float | None = None
        source = "window"

        # 1. Recent window from per-request spend logs (primary).
        try:
            recent = await self.activity_client.fetch_recent_rate(model)
        except Exception:  # noqa: BLE001 - rate sampling must never fail the poll
            recent = None
        if recent is not None and recent > 0:
            tokens_per_s = recent
            source = "recent"

        # 2/3. Daily-activity aggregate + poll delta (fallbacks).
        try:
            metrics = await self.activity_client.fetch(model)
        except Exception:  # noqa: BLE001 - rate sampling must never fail the poll
            metrics = None
        if metrics and tokens_per_s is None:
            def _int(value: Any) -> int:
                return value if isinstance(value, (int, float)) else 0

            completion = _int(metrics.get("completion_tokens"))
            response_ms = _int(metrics.get("total_response_time_ms"))
            timed = _int(metrics.get("timed_requests"))
            baseline_key = (state.session_id, model)
            baseline = self._activity_baseline.get(baseline_key)
            self._activity_baseline[baseline_key] = {
                "completion_tokens": completion,
                "total_response_time_ms": response_ms,
                "timed_requests": timed,
            }
            # Prefer the delta over the poll window: it reflects what the
            # model did RECENTLY rather than diluting it across the whole day.
            if baseline is not None:
                delta_completion = completion - baseline["completion_tokens"]
                delta_ms = response_ms - baseline["total_response_time_ms"]
                if delta_completion > 0 and delta_ms > 0:
                    tokens_per_s = delta_completion / (delta_ms / 1000.0)
                    source = "delta"
            if tokens_per_s is None and timed > 0 and response_ms > 0:
                # Fallback: day-to-date aggregate throughput for this model.
                tokens_per_s = completion / (response_ms / 1000.0)
                source = "window"
        if tokens_per_s is None or tokens_per_s <= 0:
            return
        state.runner_status = {
            "tokens_per_s": round(tokens_per_s, 1),
            "model": model,
            "source": source,
        }
        if self.throughput_observer is not None:
            try:
                self.throughput_observer(model, dict(state.runner_status))
            except Exception:  # noqa: BLE001 - observer must never fail the poll
                pass

    async def cancel(self, session_id: str) -> PlatformTaskState:
        """Request cancellation of a running platform task.

        Cancels the gateway task (which cancels the underlying task_runner
        task at its next step boundary) and projects the local state to
        "cancelled" so the chatbot's poll loop and the delegation card see
        the terminal state immediately instead of waiting for the gateway
        round-trip. No-op for tasks that already reached a terminal state.
        """
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            session = await self.session_store.get(session_id)
            if session is None:
                raise LookupError(f"Session {session_id} was not found.")
            data = session.state.get(PLATFORM_TASK_STATE_KEY)
            if not isinstance(data, dict):
                raise LookupError(f"Session {session_id} has no platform task.")
            state = PlatformTaskState.from_dict(data)
            if state.status in {"failed", "partial", "verified", "cancelled"}:
                return state
            try:
                await self.gateway.cancel(
                    subject_id=state.subject_id,
                    platform_task_id=state.platform_task_id,
                )
            except Exception as error:  # noqa: BLE001 - best-effort cancel
                # The gateway cancel is best-effort: the inner task_runner
                # task may also be cancelled directly (session-scoped), and
                # a gateway blip must not leave the user's abort request
                # unanswered. Project the local state regardless and let the
                # poll loop reconcile against the gateway's real status.
                self._trace(
                    state,
                    "platform_task_cancel_gateway_error",
                    error=str(error)[:200],
                )
            state.status = "cancelled"
            state.gateway_status = "cancelled"
            state.error = state.error or "Cancelled by user request."
            state.updated_at = utc_now()
            session.state[PLATFORM_TASK_STATE_KEY] = state.to_dict()
            await self.session_store.set(session_id, session)
            self._trace(state, "platform_task_cancel_requested")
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
                    title="Submit task to Hatchet queue for Agent Framework execution",
                    detail=(
                        "The request is submitted to the task platform gateway (the Hatchet "
                        "task queue), where a worker executes it through the Agent Framework "
                        "(MAF) task runner's step loop until the work completes or fails. "
                        "This service polls the gateway and reports the run's progress and "
                        "final evaluator evidence."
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