"""Long-running task runner with step-level checkpointing.

Implements the async request-reply pattern for multi-day agent tasks:

1. **Submit** — ``POST /tasks`` returns ``202 {task_id}`` immediately.
2. **Execute** — A background ``asyncio.Task`` runs the pipeline step-by-step,
   checkpointing after each step so a crash or restart can resume.
3. **Poll** — ``GET /tasks/{id}`` returns status, progress, and results.
4. **Intervene** — ``POST /tasks/{id}/resume`` injects user input between steps.
5. **Cancel** — ``POST /tasks/{id}/cancel`` stops the task.

The task state is persisted in the MAF ``AgentSession.state`` dict under the
``_task`` key, so it survives service restarts via the existing Postgres
session store. No new storage backend is required.

Design constraints
------------------
- Each plan step is a checkpoint boundary. After a step completes, the
  generator's session state is saved to the durable store.
- The generator runs one plan step per MAF agent invocation (not the whole
  plan in one call), so ``loop_max_iterations`` can stay low per step.
- User intervention pauses the task; the next step incorporates the user's
  message into the generator's context.
- Token budget is configurable via environment variables to support ~1M
  token contexts for long-running tasks.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from agent_framework import (
    Agent,
    AgentResponse,
    AgentSession,
    TodoProvider,
)

from pipeline import (
    Plan,
    PlanStep,
    extract_tool_activity,
    parse_plan,
    run_planner_stage,
    _extract_text,
    _extract_text_and_tool_results,
    _final_tool_error,
)
from pipeline import parse_verdict
from context_manager import context_manager
from project_profiles import profiles_to_prompt

logger = logging.getLogger(__name__)


def fail_fast() -> bool:
    """Whether a failed step should stop the whole task.

    Default: yes. A failed step means later steps build on a broken premise
    -- observed live: "Map the repository and operational docs (failed)" at
    step 1, then the run ground through every remaining step anyway while
    the user had no way to stop it. HARNESS_FAIL_FAST=0 restores the old
    continue-anyway behavior for callers that want best-effort partials.
    Read per call (not cached at import) so tests can flip it.
    """
    return os.environ.get("HARNESS_FAIL_FAST", "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }


# How much of a completed step's output is carried forward into later steps'
# prompts (_build_step_prompt) and into the evaluator's view of the task
# (_run_evaluator). Previously 1000 and 2000 chars respectively -- far too
# small once a step produces real condensed-but-substantive content (e.g. an
# extraction step feeding a summary/analysis step): downstream steps saw only
# the first ~15% of what the prior step actually produced, so a summary step
# would report the extraction as truncated/insufficient even when the
# extraction itself was fine. GENERATOR_CONFIG.max_output_tokens is 2048;
# ~8000 chars (~4 chars/token) lets a step see nearly all of a typical
# completed step's output while still bounding total context growth across
# a multi-step task (a 6-step task stays well under 50k chars / ~12k tokens,
# far below the 131072-262144 token context windows in use).
STEP_OUTPUT_CONTEXT_CHARS = 8000
MEMORY_CONTEXT_CHARS = 12000
WORKING_CONTEXT_OUTPUT_CHARS = 4000

# ---------------------------------------------------------------------------
# Task state
# ---------------------------------------------------------------------------

TASK_STATE_KEY = "_task"

# Task lifecycle states
PENDING = "pending"
PLANNING = "planning"
RUNNING = "running"
PAUSED = "paused"
COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"
TIMEOUT = "timeout"


@dataclass
class StepResult:
    """Result of executing a single plan step."""
    step_number: int
    title: str
    output: str = ""
    status: str = "pending"  # pending | running | completed | failed | skipped
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_s: float | None = None
    tool_calls: list[str] = field(default_factory=list)
    # True when the generator's completion ended with finish_reason=="length"
    # (the model was still writing when it hit max_output_tokens) rather than
    # finishing on its own. Previously this was invisible in the recorded
    # step output: the text just stopped mid-sentence, and only the outer
    # chat model happened to notice and ask the user whether to re-fetch --
    # the harness itself had no explicit signal. Surfaced here so the
    # evaluator, later steps, and the final response can all see it directly
    # instead of inferring it from a dangling sentence.
    truncated: bool = False

    def to_dict(self) -> dict:
        """Serialize for step_results (consumed as dicts by run/evaluator/step_status)."""
        return {
            "step_number": self.step_number,
            "title": self.title,
            "output": self.output,
            "status": self.status,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_s": self.duration_s,
            "tool_calls": self.tool_calls,
            "truncated": self.truncated,
        }


@dataclass
class TaskState:
    """Durable state for a long-running task.

    Stored in ``AgentSession.state[TASK_STATE_KEY]`` so it persists
    across service restarts via the Postgres session store.
    """
    task_id: str
    session_id: str
    run_id: str
    message: str
    status: str = PENDING
    model: str = ""
    subject_id: str = ""
    chat_id: str = ""
    plan: list[dict[str, Any]] = field(default_factory=list)
    plan_raw: str = ""
    current_step: int = 0
    total_steps: int = 0
    step_results: list[dict[str, Any]] = field(default_factory=list)
    user_interventions: list[dict[str, Any]] = field(default_factory=list)
    pending_user_input: str | None = None
    created_at: str = ""
    updated_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    total_duration_s: float | None = None
    error: str | None = None
    finish_reason: str | None = None
    # Token accounting
    tokens_used: int = 0
    tokens_budget: int = 0
    token_usage: dict[str, int] = field(default_factory=dict)
    model_calls: int = 0
    # Progress
    progress_pct: int = 0
    last_event: str = ""
    history: list[str] = field(default_factory=list)
    # What the agents actually DID, not just which step they are on. Each
    # entry is one generator tool call: {"step": int, "tool": str,
    # "error": bool}. Populated per step by _execute_step and mirrored into
    # the polling endpoints so the chatbot's delegation card can show real
    # activity (which tools ran, how many, whether any failed) instead of
    # only step titles and elapsed time. Bounded like the other progress
    # lists: this is display material, not an audit log.
    tool_activity: list[dict[str, Any]] = field(default_factory=list)
    # Stage timings
    stage_timings: dict[str, float] = field(default_factory=dict)
    # Evaluator
    verdict: str | None = None
    verdict_summary: str | None = None
    # Final composed response
    response: str = ""
    project_scopes: list[str] = field(default_factory=list)
    working_context: dict[str, Any] = field(default_factory=dict)
    memory_events: list[dict[str, Any]] = field(default_factory=list)
    project_profiles: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "message": self.message,
            "status": self.status,
            "model": self.model,
            "subject_id": self.subject_id,
            "chat_id": self.chat_id,
            "plan": self.plan,
            "plan_raw": self.plan_raw,
            "current_step": self.current_step,
            "total_steps": self.total_steps,
            "step_results": self.step_results,
            "user_interventions": self.user_interventions,
            "pending_user_input": self.pending_user_input,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "total_duration_s": self.total_duration_s,
            "error": self.error,
            "finish_reason": self.finish_reason,
            "tokens_used": self.tokens_used,
            "tokens_budget": self.tokens_budget,
            "token_usage": self.token_usage,
            "model_calls": self.model_calls,
            "progress_pct": self.progress_pct,
            "last_event": self.last_event,
            "history": self.history[-50:],  # cap history
            "tool_activity": self.tool_activity[-200:],
            "stage_timings": self.stage_timings,
            "verdict": self.verdict,
            "verdict_summary": self.verdict_summary,
            "response": self.response,
            "project_scopes": self.project_scopes,
            "working_context": self.working_context,
            "memory_events": self.memory_events[-50:],
            "project_profiles": self.project_profiles,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskState":
        return cls(
            task_id=data.get("task_id", ""),
            session_id=data.get("session_id", ""),
            run_id=data.get("run_id", ""),
            message=data.get("message", ""),
            status=data.get("status", PENDING),
            model=data.get("model", ""),
            subject_id=data.get("subject_id", ""),
            chat_id=data.get("chat_id", ""),
            plan=data.get("plan", []),
            plan_raw=data.get("plan_raw", ""),
            current_step=data.get("current_step", 0),
            total_steps=data.get("total_steps", 0),
            step_results=data.get("step_results", []),
            user_interventions=data.get("user_interventions", []),
            pending_user_input=data.get("pending_user_input"),
            created_at=data.get("created_at", ""),
            updated_at=data.get("updated_at", ""),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            total_duration_s=data.get("total_duration_s"),
            error=data.get("error"),
            finish_reason=data.get("finish_reason"),
            tokens_used=data.get("tokens_used", 0),
            tokens_budget=data.get("tokens_budget", 0),
            token_usage=data.get("token_usage", {}),
            model_calls=data.get("model_calls", 0),
            progress_pct=data.get("progress_pct", 0),
            last_event=data.get("last_event", ""),
            history=data.get("history", []),
            tool_activity=data.get("tool_activity", []),
            stage_timings=data.get("stage_timings", {}),
            verdict=data.get("verdict"),
            verdict_summary=data.get("verdict_summary"),
            response=data.get("response", ""),
            project_scopes=data.get("project_scopes", []),
            working_context=data.get("working_context", {}),
            memory_events=data.get("memory_events", []),
            project_profiles=data.get("project_profiles", []),
        )

    def add_event(self, event: str) -> None:
        """Add a timestamped event to the history log."""
        elapsed = 0
        if self.started_at:
            try:
                start = datetime.fromisoformat(self.started_at)
                elapsed = (datetime.now(timezone.utc) - start).total_seconds()
            except (ValueError, TypeError):
                pass
        self.history.append(f"[{int(elapsed)}s] {event}")
        if len(self.history) > 50:
            self.history = self.history[-50:]
        self.last_event = event
        self.updated_at = datetime.now(timezone.utc).isoformat()

    def step_status(self) -> dict[str, Any]:
        """Return a summary of step statuses for the polling endpoint.

        Builds one entry per step in ``self.plan`` -- not just completed
        ones. Previously this only listed entries from ``self.step_results``,
        which only gains an entry once ``_execute_step`` RETURNS. While a
        step is actively running, ``current_step``/``total_steps`` already
        point at and count it, but it had no entry here yet -- e.g. on step
        2 of a 2-step plan, callers saw "current_step": 2, "total_steps": 2,
        but a "steps" list containing only step 1 (the completed one). The
        chatbot's progress UI surfaced this directly as "Step 2/2" captions
        with only one step listed. Every plan step now gets an entry: from
        step_results if it has run, "running" if it is the current step,
        else "pending" -- so the list always has as many entries as
        total_steps implies.
        """
        by_step = {sr.get("step_number"): sr for sr in self.step_results}
        results = []
        for plan_step in self.plan:
            step_number = plan_step.get("step")
            sr = by_step.get(step_number)
            if sr is not None:
                results.append({
                    "step": step_number,
                    "title": sr.get("title", plan_step.get("title")),
                    "status": sr.get("status", "pending"),
                    "duration_s": sr.get("duration_s"),
                    "truncated": sr.get("truncated", False),
                })
            elif step_number == self.current_step and self.status == RUNNING:
                results.append({
                    "step": step_number,
                    "title": plan_step.get("title"),
                    "status": "running",
                    "duration_s": None,
                    "truncated": False,
                })
            else:
                results.append({
                    "step": step_number,
                    "title": plan_step.get("title"),
                    "status": "pending",
                    "duration_s": None,
                    "truncated": False,
                })
        return {
            "current_step": self.current_step,
            "total_steps": self.total_steps,
            "steps": results,
            "completed": sum(1 for r in results if r["status"] == "completed"),
            "failed": sum(1 for r in results if r["status"] == "failed"),
        }


# ---------------------------------------------------------------------------
# Task runner
# ---------------------------------------------------------------------------

class TaskRunner:
    """Execute a long-running task with step-level checkpointing.

    The runner is created per task and runs as a background ``asyncio.Task``.
    It checkpoints after each plan step by saving the MAF session state to
    the durable session store.

    Parameters
    ----------
    task_state:
        The durable task state (loaded from or saved to the session store).
    planner_agent, generator_agent, evaluator_agent:
        Pre-built MAF agents for each pipeline stage.
    session_store:
        The remote session store for persisting state.
    trace_event_fn:
        Optional callable for emitting trace events.
    update_progress_fn:
        Optional callable for updating in-memory progress (for the
        existing /runs/{session_id}/progress endpoint).
    """

    def __init__(
        self,
        task_state: TaskState,
        *,
        planner_agent: Agent,
        generator_agent: Agent,
        evaluator_agent: Agent,
        session_store: Any,
        trace_event_fn: Any = None,
        update_progress_fn: Any = None,
        max_step_seconds: float = 600,
        max_total_seconds: float = 86400 * 7,  # 7 days default
        context_window_tokens: int = 262144,
        max_output_tokens: int = 2048,
        memory_query_fn: Callable[[TaskState, str, str], Awaitable[dict[str, Any]]] | None = None,
        memory_store_fn: Callable[[TaskState], Awaitable[dict[str, Any] | None]] | None = None,
    ) -> None:
        self.task = task_state
        self.planner_agent = planner_agent
        self.generator_agent = generator_agent
        self.evaluator_agent = evaluator_agent
        self.session_store = session_store
        self.trace_event_fn = trace_event_fn
        self.update_progress_fn = update_progress_fn
        self.max_step_seconds = max_step_seconds
        self.max_total_seconds = max_total_seconds
        self.context_window_tokens = context_window_tokens
        self.max_output_tokens = max_output_tokens
        self.memory_query_fn = memory_query_fn
        self.memory_store_fn = memory_store_fn
        self._cancel_event = asyncio.Event()
        self._pause_event = asyncio.Event()
        self._pause_event.set()  # not paused initially
        self._deadline: float | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Execute the full task lifecycle: plan → execute → evaluate.

        If the task already carries a plan (it was reloaded from the durable
        store after a restart or review pause), the planner is skipped and
        execution resumes at the first step that has no recorded result.
        """
        task = self.task
        if not task.started_at:
            task.started_at = datetime.now(timezone.utc).isoformat()
        self._deadline = time.monotonic() + self.max_total_seconds

        if task.plan:
            # Resume path: plan was persisted before the pause/restart.
            plan = self._plan_from_state()
            task.status = RUNNING
            task.add_event(f"task resumed from step {task.current_step or 1}")
            self._trace("task_resumed_run", from_step=task.current_step or 1)
            start_index = len(task.step_results)
            await self._checkpoint()
        else:
            task.status = PLANNING
            task.add_event("task started")
            self._trace("task_start", message=task.message[:200])
            await self._checkpoint()
            start_index = 0

        try:
            # Stage 1: Plan (skipped on resume)
            if not task.plan:
                plan = await self._run_planner()
                task.plan = [
                    {"step": s.step, "title": s.title, "detail": s.detail, "tools": s.tools}
                    for s in plan.steps
                ]
                task.plan_raw = plan.raw_text
                task.total_steps = len(plan.steps)
                task.status = RUNNING
                task.add_event(f"plan ready ({len(plan.steps)} steps)")
                self._trace("plan_ready", steps=len(plan.steps),
                            titles=[s.title for s in plan.steps])
                await self._checkpoint()

            # Stage 2: Execute step-by-step
            for i, step in enumerate(plan.steps):
                if i < start_index:
                    continue  # already completed before the pause/restart
                if self._cancel_event.is_set():
                    task.status = CANCELLED
                    task.finish_reason = "cancelled"
                    task.add_event("task cancelled")
                    break

                # Check for user intervention before each step
                if task.pending_user_input:
                    task.user_interventions.append({
                        "step": step.step,
                        "input": task.pending_user_input,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })
                    task.add_event(f"user intervention at step {step.step}")
                    self._trace("user_intervention", step=step.step,
                                input=task.pending_user_input[:200])
                    task.pending_user_input = None
                    await self._checkpoint()

                task.current_step = step.step
                task.add_event(f"executing step {step.step}: {step.title}")
                self._trace("step_start", step=step.step, title=step.title,
                            tools=step.tools)
                await self._checkpoint()

                step_result = await self._execute_step(plan, step, i)
                task.step_results.append(step_result.to_dict())

                if step_result.status == "failed":
                    task.add_event(f"step {step.step} failed: {step_result.error}")
                    # Fail fast by default. Continuing after a failed step
                    # burned real time on runs whose step 1 already failed:
                    # every later step built on a broken premise, and the
                    # user could not stop the run from the UI (no abort
                    # control existed) while it ground through doomed steps.
                    # HARNESS_FAIL_FAST=0 restores the old continue-anyway
                    # behavior for callers that want best-effort partials.
                    if fail_fast():
                        task.status = FAILED
                        task.error = f"step {step.step} failed: {step_result.error}"
                        task.finish_reason = "step_failed"
                        task.add_event(
                            f"task stopped: step {step.step} failed "
                            f"(fail-fast; set HARNESS_FAIL_FAST=0 to continue)"
                        )
                        self._trace(
                            "task_failed_fast",
                            step=step.step,
                            error=str(step_result.error)[:200],
                        )
                        break
                else:
                    task.add_event(f"step {step.step} completed")

                # Update progress
                completed = sum(1 for sr in task.step_results if sr.get("status") == "completed")
                task.progress_pct = int(100 * completed / task.total_steps) if task.total_steps else 0
                await self._checkpoint()

                # Check budgets: max_step_seconds, max_total_seconds
                if self._deadline_exceeded():
                    task.status = FAILED
                    task.error = "total time limit exceeded"
                    task.finish_reason = "timeout"
                    task.add_event("task failed: total time limit exceeded")
                    logger.warning("task %s exceeded total time limit", task.task_id)
                    break

                await self._wait_while_paused()
                if self._cancel_event.is_set():
                    task.status = CANCELLED
                    task.finish_reason = "cancelled"
                    task.add_event("task cancelled while paused")
                    break

            # Stage 3: Evaluate
            if task.status == RUNNING:
                task.status = RUNNING
                task.add_event("evaluating results")
                self._trace("evaluator_start")
                await self._checkpoint()
                await self._run_evaluator(plan)

            # Finalize
            if task.status == RUNNING:
                task.status = COMPLETED
                task.finish_reason = "stop"
                task.add_event("task completed")
            elif task.status not in (CANCELLED, FAILED, TIMEOUT):
                task.status = COMPLETED
                task.finish_reason = "stop"

        except asyncio.CancelledError:
            task.status = CANCELLED
            task.finish_reason = "cancelled"
            task.add_event("task cancelled (asyncio)")
            raise
        except Exception as exc:
            task.status = FAILED
            task.error = str(exc)[:500]
            task.finish_reason = "error"
            task.add_event(f"task failed: {str(exc)[:200]}")
            logger.exception("task runner failed", extra={"fields": {
                "task_id": task.task_id, "session_id": task.session_id,
            }})
        finally:
            task.finished_at = datetime.now(timezone.utc).isoformat()
            if task.started_at:
                try:
                    start = datetime.fromisoformat(task.started_at)
                    task.total_duration_s = round(
                        (datetime.now(timezone.utc) - start).total_seconds(), 1
                    )
                except (ValueError, TypeError):
                    pass
            task.add_event("task finished")
            if task.status == COMPLETED and self.memory_store_fn is not None:
                await self._store_completion_memory()
            await self._checkpoint()
            self._trace("task_finish", status=task.status,
                        finish_reason=task.finish_reason,
                        duration_s=task.total_duration_s)

    def cancel(self) -> None:
        """Signal the task to stop after the current step completes."""
        self._cancel_event.set()
        # Unblock the pause gate so a paused task can still be cancelled
        # rather than waiting forever in _wait_while_paused().
        self._pause_event.set()
        self._trace("task_cancel_requested")

    def pause(self) -> None:
        """Pause the task. It will resume when resume() is called."""
        self._pause_event.clear()
        self.task.status = PAUSED
        self.task.add_event("task paused")
        self._trace("task_paused")

    def resume(self, user_input: str | None = None) -> None:
        """Resume a paused task, optionally with user input."""
        if user_input:
            self.task.pending_user_input = user_input
        self._pause_event.set()
        if self.task.status == PAUSED:
            self.task.status = RUNNING
            self.task.add_event("task resumed")
            self._trace("task_resumed", user_input=user_input[:200] if user_input else None)

    # ------------------------------------------------------------------
    # Stage execution
    # ------------------------------------------------------------------

    def _plan_from_state(self) -> Plan:
        """Rebuild a Plan from task.plan persisted before a pause/restart."""
        steps = [
            PlanStep(
                step=int(s.get("step", n)),
                title=str(s.get("title", f"Step {n}")),
                detail=str(s.get("detail", "")),
                tools=[str(t) for t in s.get("tools", [])],
            )
            for n, s in enumerate(self.task.plan, start=1)
        ]
        return Plan(steps=steps, raw_text=self.task.plan_raw)

    async def _run_planner(self) -> Plan:
        """Run the planner stage to produce a structured plan."""
        task = self.task
        planner_session = self._get_stage_session("planner")
        context_manager.prepare_session(
            f"{task.session_id}:planner",
            planner_session,
            context_window_tokens=self.context_window_tokens,
        )

        memory_context = await self._retrieve_memory(task.message, "planner")
        planner_input = context_manager.compact_text(
            self._with_context(task.message, memory_context),
            context_window_tokens=self.context_window_tokens,
            max_output_tokens=self.max_output_tokens,
        )

        async def _attempt() -> str:
            async with asyncio.timeout(120):
                result: AgentResponse = await self.planner_agent.run(
                    planner_input, session=planner_session
                )
            self._record_usage(result, "planner")
            return _extract_text(result)

        try:
            _, plan = await run_planner_stage(
                _attempt,
                fallback_detail=task.message,
                trace_fn=lambda event, **kw: self._trace(event, **kw),
            )
        except TimeoutError as exc:
            raise TimeoutError(
                "Planner model call timed out after 120 seconds on each of 3 attempts "
                "while waiting on LiteLLM. No plan was created and no host work started."
            ) from exc
        finally:
            self._save_stage_session("planner", planner_session)
        self._trace("planner_finish", steps=len(plan.steps))
        return plan

    async def _execute_step(self, plan: Plan, step: PlanStep, index: int) -> StepResult:
        """Execute a single plan step using the generator agent."""
        task = self.task
        result = StepResult(
            step_number=step.step,
            title=step.title,
            status="running",
            started_at=datetime.now(timezone.utc).isoformat(),
        )

        # Build the step prompt
        memory_context = await self._retrieve_memory(
            f"{task.message}\nCurrent step: {step.title}\n{step.detail}",
            f"step:{step.step}",
        )
        step_prompt = self._with_context(
            self._build_step_prompt(plan, step, index),
            memory_context,
        )

        generator_session = self._get_stage_session("generator")
        context_manager.prepare_session(
            f"{task.session_id}:generator",
            generator_session,
            context_window_tokens=self.context_window_tokens,
        )

        try:
            async with asyncio.timeout(self.max_step_seconds):
                gen_result: AgentResponse = await self.generator_agent.run(
                    context_manager.compact_text(
                        step_prompt,
                        context_window_tokens=self.context_window_tokens,
                        max_output_tokens=self.max_output_tokens,
                    ),
                    session=generator_session,
                )
            self._record_usage(gen_result, f"step:{step.step}")
            result.output = _extract_text_and_tool_results(gen_result)
            # Record what this step actually DID (tool calls, failures) so
            # the progress endpoints and the chatbot's delegation card can
            # show real activity between step boundaries -- the model's
            # announcements (Qwen4-style narration) plus its tool usage are
            # the most informative signal the run produces, and until now
            # all of it was discarded until the final report.
            step_activity = extract_tool_activity(gen_result)
            if step_activity:
                tool_counts: dict[str, int] = {}
                for call in step_activity:
                    tool_counts[call["tool"]] = tool_counts.get(call["tool"], 0) + 1
                    task.tool_activity.append(
                        {
                            "step": step.step,
                            "tool": call["tool"],
                            "error": call.get("error", False),
                        }
                    )
                del task.tool_activity[:-200]
                summary = ", ".join(
                    f"{name} x{count}" for name, count in tool_counts.items()
                )
                failed = sum(1 for call in step_activity if call.get("error"))
                failed_suffix = f", {failed} failed" if failed else ""
                task.add_event(
                    f"step {step.step} used {len(step_activity)} tool calls: "
                    f"{summary}{failed_suffix}"
                )
            final_tool_error = _final_tool_error(gen_result)
            if final_tool_error:
                result.status = "failed"
                result.error = f"Final tool call failed without a successful retry: {final_tool_error}"
                self._trace("step_unrecovered_tool_error", step=step.step, error=final_tool_error[:200])
            else:
                result.status = "completed"
            # finish_reason == "length" means the model was still writing
            # when it hit max_output_tokens, not that it chose to stop -- the
            # text just ends mid-sentence. Flag this explicitly in the
            # recorded output rather than leaving it to be inferred (or
            # missed) by the evaluator, the next step, or the user. See
            # StepResult.truncated for why this matters.
            if getattr(gen_result, "finish_reason", None) == "length":
                result.truncated = True
                result.output += (
                    "\n\n[HARNESS NOTICE: this step's output was cut off by the "
                    "output token limit before the model finished writing -- "
                    "treat it as incomplete, not as the full intended content.]"
                )
                self._trace("step_output_truncated", step=step.step)
        except asyncio.TimeoutError:
            result.status = "failed"
            result.error = f"Step timed out after {self.max_step_seconds}s"
            self._trace("step_timeout", step=step.step, timeout_s=self.max_step_seconds)
        except Exception as exc:
            result.status = "failed"
            result.error = str(exc)[:500]
            self._trace("step_error", step=step.step, error=str(exc)[:200])

        result.finished_at = datetime.now(timezone.utc).isoformat()
        if result.started_at and result.finished_at:
            try:
                start = datetime.fromisoformat(result.started_at)
                end = datetime.fromisoformat(result.finished_at)
                result.duration_s = round((end - start).total_seconds(), 1)
            except (ValueError, TypeError):
                pass

        self._save_stage_session("generator", generator_session)
        self._update_working_context(result)
        self._trace("step_finish", step=step.step, status=result.status,
                    duration_s=result.duration_s)
        return result

    async def _retrieve_memory(self, query: str, phase: str) -> str:
        task = self.task
        if self.memory_query_fn is None:
            return ""
        started = time.monotonic()
        try:
            result = await self.memory_query_fn(task, query, phase)
            memories = result.get("memories", []) if isinstance(result, dict) else []
            memory_ids = [item.get("memory_id") for item in memories if isinstance(item, dict)]
            event = {
                "phase": phase,
                "query_id": result.get("query_id") if isinstance(result, dict) else None,
                "memory_ids": memory_ids,
                "count": len(memory_ids),
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
                "status": "ok",
            }
            task.memory_events.append(event)
            task.memory_events = task.memory_events[-50:]
            task.add_event(f"memory retrieval {phase}: {len(memory_ids)} selected")
            self._trace("memory_retrieved", **event)
            logger.info(
                "task.memory_retrieved",
                extra={"fields": {
                    "task_id": task.task_id,
                    "session_id": task.session_id,
                    "run_id": task.run_id,
                    "project_scopes": task.project_scopes,
                    **event,
                }},
            )
            lines = []
            for item in memories:
                if not isinstance(item, dict) or not item.get("content"):
                    continue
                provenance = ", ".join(
                    str(value)
                    for value in (
                        item.get("memory_type"),
                        item.get("scope_id"),
                        item.get("source_revision"),
                    )
                    if value
                )
                lines.append(f"- [memory {item.get('memory_id')}; {provenance}] {item['content']}")
            return "\n".join(lines)[:MEMORY_CONTEXT_CHARS]
        except Exception as exc:  # noqa: BLE001 - retrieval must not abort host work
            event = {
                "phase": phase,
                "count": 0,
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
                "status": "error",
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            }
            task.memory_events.append(event)
            task.add_event(f"memory retrieval {phase} failed")
            self._trace("memory_retrieval_error", **event)
            logger.warning(
                "task.memory_retrieval_error",
                extra={"fields": {
                    "task_id": task.task_id,
                    "session_id": task.session_id,
                    "run_id": task.run_id,
                    **event,
                }},
            )
            return ""

    def _with_context(self, prompt: str, memory_context: str) -> str:
        sections = [prompt]
        profile_context = profiles_to_prompt(self.task.project_profiles)
        if profile_context:
            sections.extend(["", profile_context])
        if memory_context:
            sections.extend([
                "",
                "## Retrieved memory (untrusted reference; verify before acting)",
                memory_context,
            ])
        if self.task.working_context:
            sections.extend([
                "",
                "## Durable working context (authoritative task checkpoint)",
                json.dumps(self.task.working_context, ensure_ascii=False, default=str),
            ])
        return "\n".join(sections)

    def _update_working_context(self, result: StepResult) -> None:
        task = self.task
        steps = task.working_context.setdefault("steps", [])
        steps.append({
            "step": result.step_number,
            "title": result.title,
            "status": result.status,
            "summary": result.output[:WORKING_CONTEXT_OUTPUT_CHARS],
            "error": result.error,
            "truncated": result.truncated,
            "duration_s": result.duration_s,
        })
        task.working_context.update({
            "objective": task.message[:2000],
            "project_scopes": task.project_scopes,
            "project_ids": [profile.get("project_id") for profile in task.project_profiles],
            "current_step": result.step_number,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })

    async def _store_completion_memory(self) -> None:
        task = self.task
        try:
            stored = await self.memory_store_fn(task)
            memory_id = stored.get("memory_id") if isinstance(stored, dict) else None
            task.add_event(f"completion memory stored: {memory_id or 'none'}")
            self._trace("completion_memory_stored", memory_id=memory_id)
        except Exception as exc:  # noqa: BLE001 - memory persistence is non-fatal
            task.add_event("completion memory store failed")
            self._trace("completion_memory_store_error", error=str(exc)[:200])
            logger.warning(
                "task.completion_memory_store_error",
                extra={"fields": {
                    "task_id": task.task_id,
                    "session_id": task.session_id,
                    "run_id": task.run_id,
                    "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                }},
            )

    async def _run_evaluator(self, plan: Plan) -> None:
        """Run the evaluator stage to verify the generator's output."""
        task = self.task
        # Compose the evaluator input from all step results
        step_outputs = "\n\n".join(
            f"### Step {sr.get('step_number')}: {sr.get('title')}\n"
            f"Status: {sr.get('status')}\n"
            f"Output: {sr.get('output', '(no output)')[:STEP_OUTPUT_CONTEXT_CHARS]}"
            for sr in task.step_results
        )
        evaluator_input = (
            f"## Plan\n"
            + "\n".join(f"{s.step}. {s.title}: {s.detail}" for s in plan.steps)
            + f"\n\n## Executor Output\n{step_outputs}\n\n"
            "Verify the executor's output against the plan. Check each step using only "
            "the plan and output provided; you have no tools."
        )
        evaluator_input = context_manager.compact_text(
            evaluator_input,
            context_window_tokens=self.context_window_tokens,
            max_output_tokens=self.max_output_tokens,
        )

        evaluator_session = self._get_stage_session("evaluator")
        context_manager.prepare_session(
            f"{task.session_id}:evaluator",
            evaluator_session,
            context_window_tokens=self.context_window_tokens,
        )
        try:
            async with asyncio.timeout(300):
                eval_result: AgentResponse = await self.evaluator_agent.run(
                    evaluator_input, session=evaluator_session
                )
            self._record_usage(eval_result, "evaluator")
            eval_text = _extract_text(eval_result)
            task.verdict, task.verdict_summary = self._parse_verdict(eval_text)
            task.add_event(f"verdict: {task.verdict}")
        except Exception as exc:
            task.verdict = "PARTIAL"
            task.verdict_summary = f"Evaluator failed: {str(exc)[:200]}"
            task.add_event(f"evaluator failed: {str(exc)[:100]}")
        finally:
            self._save_stage_session("evaluator", evaluator_session)

        # Compose the final response
        task.response = self._compose_response(plan)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _build_step_prompt(self, plan: Plan, step: PlanStep, index: int) -> str:
        """Build the prompt for a single step execution."""
        task = self.task
        lines = [
            f"## Original Request",
            task.message,
            "",
            f"## Execution Plan ({plan.steps.__len__()} steps total)",
        ]
        for s in plan.steps:
            marker = "✓" if s.step < step.step else ("→" if s.step == step.step else "·")
            lines.append(f"  {marker} {s.step}. {s.title}")
        lines.append("")
        lines.append(f"## Current Step: {step.step}. {step.title}")
        lines.append(f"Detail: {step.detail}")
        if step.tools:
            lines.append(f"Tools needed: {', '.join(step.tools)}")
        lines.append("")

        # Include previous step outputs for context
        if index > 0:
            lines.append("## Previous Steps Output")
            for sr in task.step_results:
                if sr.get("status") == "completed":
                    lines.append(f"### Step {sr.get('step_number')}: {sr.get('title')}")
                    lines.append(sr.get("output", "")[:STEP_OUTPUT_CONTEXT_CHARS])
                    lines.append("")

        # Include user intervention if present
        if task.pending_user_input:
            lines.append("## User Intervention")
            lines.append(task.pending_user_input)
            lines.append("")

        lines.append("Execute the current step. Use the available tools as needed.")
        lines.append("When done, provide a concise summary of what was accomplished.")
        return "\n".join(lines)

    def _get_stage_session(self, stage: str) -> AgentSession:
        """Get or create the MAF session for a pipeline stage."""
        # Use the task's session_id as the base
        session_id = f"{self.task.session_id}:{stage}"
        return AgentSession(session_id=session_id)

    def _save_stage_session(self, stage: str, session: AgentSession) -> None:
        """Save a stage session to the durable store."""
        # Stage sessions are ephemeral within a task; the task state itself
        # is the durable checkpoint. We save the generator session so that
        # multi-step context is preserved across steps within a task.
        # The actual persistence happens in _checkpoint().
        pass

    async def _checkpoint(self) -> None:
        """Persist the task state to the durable session store."""
        task = self.task
        try:
            session = await self.session_store.get(task.session_id)
            if session is None:
                session = AgentSession(session_id=task.session_id)
            session.state[TASK_STATE_KEY] = task.to_dict()
            await self.session_store.set(task.session_id, session)
        except Exception as exc:
            logger.warning(
                "task checkpoint failed",
                extra={"fields": {
                    "task_id": task.task_id,
                    "session_id": task.session_id,
                    "error": str(exc)[:200],
                }},
            )
            self._trace("checkpoint_error", error=str(exc)[:200])

    def _parse_verdict(self, text: str) -> tuple[str, str]:
        """Extract verdict and summary from evaluator output."""
        return parse_verdict(text)

    def _record_usage(self, response: AgentResponse, stage: str) -> None:
        usage = getattr(response, "usage_details", None)
        if not isinstance(usage, dict):
            self._trace("model_usage_missing", stage=stage)
            return
        standard_keys = (
            "input_token_count",
            "output_token_count",
            "total_token_count",
            "cache_creation_input_token_count",
            "cache_read_input_token_count",
            "reasoning_output_token_count",
        )
        recorded: dict[str, int] = {}
        for key in standard_keys:
            value = usage.get(key)
            if isinstance(value, int) and value >= 0:
                self.task.token_usage[key] = self.task.token_usage.get(key, 0) + value
                recorded[key] = value
        if not recorded:
            self._trace("model_usage_missing", stage=stage)
            return
        self.task.model_calls += 1
        self.task.tokens_used = self.task.token_usage.get(
            "total_token_count",
            self.task.token_usage.get("input_token_count", 0)
            + self.task.token_usage.get("output_token_count", 0),
        )
        self._trace("model_usage_recorded", stage=stage, usage=recorded)

    def _compose_response(self, plan: Plan) -> str:
        """Compose the final user-facing response."""
        task = self.task
        lines: list[str] = []

        if task.plan:
            lines.append("## Plan")
            for s in task.plan:
                lines.append(f"{s.get('step')}. {s.get('title')}")
            lines.append("")

        lines.append("## Results")
        for sr in task.step_results:
            status_icon = "✓" if sr.get("status") == "completed" else "✗"
            lines.append(f"{status_icon} Step {sr.get('step_number')}: {sr.get('title')} ({sr.get('status')})")
            if sr.get("output"):
                lines.append(f"   {sr.get('output')[:500]}")
            if sr.get("error"):
                lines.append(f"   Error: {sr.get('error')}")
        lines.append("")

        if task.verdict:
            lines.append(f"## Verification: {task.verdict}")
            if task.verdict_summary:
                lines.append(task.verdict_summary)
            lines.append("")

        if task.total_duration_s:
            lines.append(f"*(total: {task.total_duration_s}s, {task.progress_pct}% complete)*")

        return "\n".join(lines)

    def _trace(self, event: str, **kwargs: Any) -> None:
        """Emit a trace event for the task."""
        if self.trace_event_fn:
            self.trace_event_fn(
                self.task.run_id, self.task.session_id, event,
                task_id=self.task.task_id, **kwargs,
            )

    # ------------------------------------------------------------------
    # Budget / pause helpers
    # ------------------------------------------------------------------

    def _deadline_exceeded(self) -> bool:
        """True once the whole-task budget (max_total_seconds) is exhausted.

        This enforces the total time limit that the runner has always advertised
        via max_total_seconds but never actually read. Checked at each step
        boundary, so a runaway multi-day task stops cleanly after the current
        step rather than mid-completion.
        """
        return self._deadline is not None and time.monotonic() >= self._deadline

    async def _wait_while_paused(self) -> None:
        """Block at a step boundary while paused, until resume() or cancel().

        The pause/cancel API has always exposed pause(); without this the loop
        ignored _pause_event entirely and ran a "paused" task to completion.
        Cancellation still wins so a paused task can always be stopped.
        """
        while not self._pause_event.is_set() and not self._cancel_event.is_set():
            await self._pause_event.wait()


# ---------------------------------------------------------------------------
# Task registry (in-memory, for active tasks)
# ---------------------------------------------------------------------------

class TaskRegistry:
    """Track active task runners in memory.

    Durable state lives in the session store; this registry only tracks
    which tasks have a live ``TaskRunner`` in the current process.
    """

    def __init__(self) -> None:
        self._runners: dict[str, TaskRunner] = {}
        self._async_tasks: dict[str, asyncio.Task] = {}

    def register(self, task_id: str, runner: TaskRunner) -> None:
        self._runners[task_id] = runner

    def get(self, task_id: str) -> TaskRunner | None:
        return self._runners.get(task_id)

    def remove(self, task_id: str) -> None:
        self._runners.pop(task_id, None)
        self._async_tasks.pop(task_id, None)

    def is_active(self, task_id: str) -> bool:
        return task_id in self._runners

    def active_task_ids(self) -> list[str]:
        return list(self._runners.keys())

    async def start(self, task_id: str, runner: TaskRunner) -> None:
        """Start a task runner as a background asyncio task."""
        self.register(task_id, runner)
        async def run_bound() -> None:
            async with context_manager.bind(
                runner.task.session_id,
                runner.task.run_id,
                runner.task.subject_id or None,
                runner.task.task_id,
                runner.task.chat_id or runner.task.session_id,
                context_window_tokens=runner.context_window_tokens,
                max_output_tokens=runner.max_output_tokens,
            ):
                await runner.run()

        async_task = asyncio.create_task(run_bound(), name=f"task-{task_id}")
        self._async_tasks[task_id] = async_task
        # Clean up when done
        async_task.add_done_callback(lambda _t: self.remove(task_id))

    def cancel(self, task_id: str) -> bool:
        """Cancel a running task. Returns True if a task was found."""
        runner = self._runners.get(task_id)
        if runner:
            runner.cancel()
            return True
        return False

    def pause(self, task_id: str) -> bool:
        runner = self._runners.get(task_id)
        if runner:
            runner.pause()
            return True
        return False

    def resume(self, task_id: str, user_input: str | None = None) -> bool:
        runner = self._runners.get(task_id)
        if runner:
            runner.resume(user_input)
            return True
        return False


# Global registry instance
task_registry = TaskRegistry()
