"""FastAPI service hosting a Microsoft Agent Framework agent.

The agent is backed by an OpenAI-compatible chat client connected directly to
the LiteLLM proxy. Override with the ``OPENAI_BASE_URL`` / ``OPENAI_MODEL`` /
``OPENAI_API_KEY`` environment variables.

Endpoints
---------
- ``GET  /health``  liveness probe (used by the container healthcheck).
- ``GET  /``        agent metadata.
- ``POST /chat``    run the agent. Body: ``{"message": str, "session_id": str?, "run_id": str?}``.
  Pass the returned ``session_id`` back on subsequent calls to continue a
  conversation (multi-turn state is persisted to Postgres).
  Pass ``run_id`` to correlate this run across the full tool chain.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from hmac import compare_digest
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from agent_framework import (
    Agent,
    AgentResponse,
    AgentSession,
    MCPStreamableHTTPTool,
    TodoProvider,
    create_harness_agent,
    todos_remaining,
    todos_remaining_message,
)
from agent_framework.openai import OpenAIChatCompletionClient
from agent_loader import load_instructions
from context_manager import context_manager
from memory_client import MemoryServiceClient
from project_profiles import (
    PROJECT_PROFILES,
    explicit_project_root,
    resolve_project_profiles,
    resolve_project_resolution,
    resolve_verified_projects,
)
from session_store_client import RemoteSessionStore, SessionStoreError
from platform_tasks import (
    LiteLLMActivityClient,
    PlatformTaskCoordinator,
    PlatformTaskState,
    TaskGatewayClient,
    load_gateway_token,
    agent_task_session_id,
)

from pipeline import (
    PLANNER_CONFIG,
    GENERATOR_CONFIG,
    EVALUATOR_CONFIG,
    ESTIMATOR_CONFIG,
    TRIAGE_CONFIG,
    _parse_triage,
    HARNESS_MAX_FUNCTION_CALLS,
    HARNESS_MAX_FUNCTION_ITERATIONS,
    INVOCATION_LIMIT_FALLBACK_TEXT,
    apply_function_invocation_budget,
    apply_truncated_tool_call_repair,
    apply_user_query_guard,
    build_stage_agent,
    is_invocation_limit_text,
    run_pipeline,
    stop_on_invocation_limit,
    PipelineResult,
)
from task_runner import (
    TaskState,
    TaskRunner,
    TaskRegistry,
    task_registry,
    TASK_STATE_KEY,
    PENDING,
    PLANNING,
    RUNNING,
    PAUSED,
    COMPLETED,
    FAILED,
    CANCELLED,
)
from telemetry import configure_telemetry, extracted_context, shutdown_telemetry, start_span


# --- Tracing ---------------------------------------------------------------

class TraceEvent:
    """Structured trace event for a single run.

    Every event is logged as a JSON line with the ``trace.event`` logger name
    so it can be grepped and correlated by ``run_id``.
    """

    __slots__ = (
        "run_id", "session_id", "event_type", "timestamp", "data",
    )

    def __init__(self, run_id: str, session_id: str, event_type: str, **data: Any):
        self.run_id = run_id
        self.session_id = session_id
        self.event_type = event_type
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self.data = data

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "event": self.event_type,
            "timestamp": self.timestamp,
            **self.data,
        }


def trace_event(run_id: str, session_id: str, event_type: str, **data: Any) -> None:
    """Emit a structured trace event.

    Events are logged at INFO level under the ``trace`` logger so they appear
    in the same JSON log stream as the rest of the service.
    """
    event = TraceEvent(run_id, session_id, event_type, **data)
    trace_logger.info("trace.event", extra={"fields": event.to_dict()})


# Dedicated logger for trace events so they can be filtered independently.
trace_logger = logging.getLogger("trace")

# --- Configuration ---------------------------------------------------------

SERVICE_NAME = "agent-framework-service"
PREFERRED_MODEL = os.environ.get("OPENAI_MODEL", "")
BASE_URL = os.environ.get("OPENAI_BASE_URL", "http://127.0.0.1:4200/v1")
API_KEY = os.environ.get("OPENAI_API_KEY") or os.environ.get("LITELLM_MASTER_KEY", "")
MCP_URL = os.environ.get("MCP_URL", "http://agent-framework-mcp:8642/mcp")
# Liveness probe target for the MCP mesh. The primary controller (MCP_URL, the
# Ubuntu server) exposes no HTTP health route -- a bare GET to its /mcp returns
# 400 -- so its reachability is covered by mcp_runtime.connected (the number of
# tools the harness actually loaded) rather than an HTTP probe. This key instead
# health-checks the browser-mcp mesh peer, which does publish /health. Override
# to point at any MCP service's health endpoint.
MCP_HEALTH_URL = os.environ.get("MCP_HEALTH_URL", "http://127.0.0.1:8010/health")
# Browser MCP mesh peer (headless Chromium). Mounted as a second, separate MCP
# tool so the harness drives the browser directly — not via LiteLLM and not via
# the chatbot frontend. Empty string disables the browser tool entirely.
BROWSER_MCP_URL = os.environ.get("BROWSER_MCP_URL", "http://127.0.0.1:8010/mcp")


def _load_mcp_bridge_api_key() -> str | None:
    """Load MCP bridge API key from environment or env file."""
    env_file = os.environ.get("MCP_BRIDGE_ENV_FILE")
    env_key = os.environ.get("MCP_BRIDGE_API_KEY")
    if env_key:
        return env_key
    if env_file and Path(env_file).is_file():
        from dotenv import dotenv_values
        return dotenv_values(env_file).get("MCP_BRIDGE_API_KEY")
    return None


MCP_BRIDGE_API_KEY = _load_mcp_bridge_api_key()
DEPENDENCY_TIMEOUT_SECONDS = float(os.environ.get("DEPENDENCY_TIMEOUT_SECONDS", "5"))
DEPENDENCY_CHECK_INTERVAL_SECONDS = float(os.environ.get("DEPENDENCY_CHECK_INTERVAL_SECONDS", "30"))
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
HARNESS_AGENTS = ["Assistant", "model-broker-specialist", "mcp-operations-specialist"]
# Loop budget for the todo-driven harness loop. 3 iterations was too few for
# multi-step host-project work (read -> plan -> write -> validate), which caused
# runs to stop with pending todos and return a partial "status stub" instead of
# completing the changes. Overridable via env for tuning without a rebuild.
MAX_RUN_ITERATIONS = int(os.environ.get("MAX_RUN_ITERATIONS", "8"))

# The *inner* tool-calling budget (model roundtrips within a single run) is a
# separate ceiling owned by agent-framework-core and is configured in
# pipeline.py, where the rest of the stage/loop budgets live. MAX_RUN_ITERATIONS
# above only bounds the outer harness loop. Exhausting the inner budget is a
# distinct, previously silent failure mode -- see
# docs/harness-invocation-budget.md.

# 480s (8 min) was not enough headroom for multi-step host work, so this is
# 1800s (30 min). Note the original rationale here cited "~11 tok/s decode" --
# that figure was wrong by roughly 5x and has been corrected everywhere it
# appeared. Measured on the live Qwen4-35B-A3B basalt runner (2026-12-12,
# 1604 requests via its /metrics endpoint on port 8055): decode is ~52 tok/s
# (81.7 tok/s best case), so 8 iterations x 2048 output tokens is ~5 min of
# decode, not ~25 min. The headroom is still justified, but by PREFILL rather
# than decode: prefill is 76.4% of model wall-clock at ~8.2s per request
# (avg 14.5k prompt tokens, only 1.3% cache reuse), and the runner has a
# SINGLE slot, so concurrent harness requests queue head-of-line (44s waits
# observed). Keep chatbot's HARNESS_RUN_BUDGET_MS/BUSY_SESSION_WATCH_TIMEOUT_MS
# and the chat route's maxDuration in sync with this value if it changes again.
MAX_RUN_SECONDS = float(os.environ.get("MAX_RUN_SECONDS", "1800"))

# Output/context budgeting for the harness model. Without an explicit
# max_output_tokens the client sends no max_tokens, and a long multi-turn
# session (system prompt + MCP tool schemas + tool results) can consume the
# entire context window, leaving "0 output tokens" and a hard
# ContextWindowExceededError (observed as HTTP 502 from /chat). Reserving a
# fixed output budget + declaring the context window lets the framework
# compact history instead of erroring. These are host-policy ceilings; the
# broker's per-model context metadata narrows them for each request.
# 2048 tokens is ample for plans/tool calls. At the measured ~52 tok/s decode
# that is ~40s per completion (the earlier "~3 minutes" estimate came from the
# bogus 11 tok/s figure); even 8192 tokens would be ~2.5 min, not "10+".
# Output size is therefore NOT the latency constraint here -- prompt size is,
# because prefill dominates. Prefer trimming context over trimming this.
HARNESS_MAX_OUTPUT_TOKENS = int(os.environ.get("HARNESS_MAX_OUTPUT_TOKENS", "2048"))
# Lowered 262144 -> 49152. Prefill dominates latency on the local reasoning runner,
# and a 256k cap let the working prompt balloon to ~100k tokens, which the model
# read entirely in prefill before generating (the 600s step-1 timeout, 2026-12-21).
# The compaction threshold (now 24576) is the binding target; this cap is the outer
# ceiling and must not permit a giant prompt either.
HARNESS_CONTEXT_WINDOW_TOKENS = int(os.environ.get("HARNESS_CONTEXT_WINDOW_TOKENS", "49152"))

# --- Long-running task configuration ----------------------------------------
# Budgets for the task runner (multi-day plans with sporadic user intervention).
# TASK_MAX_STEP_SECONDS: max time for a single plan step (default 10 min).
# TASK_MAX_TOTAL_SECONDS: max total time for the entire task (default 7 days).
# TASK_CONTEXT_WINDOW_TOKENS: maximum context budget for task stages. LiteLLM's
#   per-model metadata narrows this host-policy ceiling for each task.
# TASK_MAX_OUTPUT_TOKENS: per-completion output budget for task stages. 2048
#   was too small for a genuinely detailed deliverable (e.g. a multi-section
#   article summary with topics/concepts/takeaways): the model hit the limit
#   mid-sentence, and the harness had no explicit signal that it happened --
#   see task_runner.py's StepResult.truncated / finish_reason=="length" check,
#   added alongside this increase so a budget that's still too small for some
#   future request is at least flagged rather than silently cut. At the
#   measured ~52 tok/s decode speed 4096 tokens is ~80s (not the ~370s an
#   earlier comment claimed from a bogus 11 tok/s figure), so it sits far
#   under TASK_MAX_STEP_SECONDS (600s) and there is room to raise it if a
#   deliverable needs more.
TASK_MAX_STEP_SECONDS = float(os.environ.get("TASK_MAX_STEP_SECONDS", "600"))
TASK_MAX_TOTAL_SECONDS = float(os.environ.get("TASK_MAX_TOTAL_SECONDS", str(86400 * 7)))
TASK_CONTEXT_WINDOW_TOKENS = int(os.environ.get("TASK_CONTEXT_WINDOW_TOKENS", "262144"))
TASK_MAX_OUTPUT_TOKENS = int(os.environ.get("TASK_MAX_OUTPUT_TOKENS", "4096"))
TASK_MEMORY_LIMIT = int(os.environ.get("TASK_MEMORY_LIMIT", "6"))
TASK_MEMORY_MAX_AGE_DAYS = int(os.environ.get("TASK_MEMORY_MAX_AGE_DAYS", "30"))
TASK_MEMORY_TTL_DAYS = int(os.environ.get("TASK_MEMORY_TTL_DAYS", "14"))
TASK_MEMORY_MIN_SIMILARITY = float(os.environ.get("TASK_MEMORY_MIN_SIMILARITY", "0.35"))

# Alert when a harness run has been active for this long, regardless of
# whether the originating chat is still open. A run reaching this age is
# already at (or very near) the MAX_RUN_SECONDS budget it will be cancelled
# at, so by default this fires once near the hard timeout rather than
# duplicating it as an early warning. Set ALERT_WEBHOOK_URL to enable; the
# alert is a no-op (logged, not sent) when it is unset.
RUN_ALERT_THRESHOLD_SECONDS = float(os.environ.get("RUN_ALERT_THRESHOLD_SECONDS", str(MAX_RUN_SECONDS)))
ALERT_WEBHOOK_URL = os.environ.get("ALERT_WEBHOOK_URL", "")

MEMORY_SERVICE_URL = os.environ.get("MEMORY_SERVICE_URL", "http://127.0.0.1:8003")
SESSION_STORE_URL = os.environ.get("SESSION_STORE_URL", "http://127.0.0.1:8012")
memory_client = MemoryServiceClient(MEMORY_SERVICE_URL)

_PROJECT_PATH_RE = re.compile(
    r"/opt/(?:dev-projects|core-services|trial-projects)/[A-Za-z0-9._-]+"
    r"|/opt/[A-Za-z0-9._-]+"
)


def _project_scopes(message: str) -> list[str]:
    """Extract canonical project roots explicitly named in a request."""
    scopes: list[str] = []
    for match in _PROJECT_PATH_RE.finditer(message):
        scope = match.group(0).rstrip(".,:;!?)]}'\"")
        if scope not in scopes:
            scopes.append(scope)
    return scopes[:10]


def _task_memory_scopes(task: TaskState) -> list[dict[str, str]]:
    scopes = [{"type": "project", "id": scope} for scope in task.project_scopes]
    scopes.extend(
        {"type": "project", "id": str(profile.get("project_id"))}
        for profile in task.project_profiles
        if profile.get("project_id")
    )
    scopes.extend([
        {"type": "session", "id": task.chat_id or task.session_id},
        {"type": "task", "id": task.session_id},
    ])
    if task.subject_id:
        scopes.append({"type": "user", "id": task.subject_id})
    return scopes


async def _query_task_memory(task: TaskState, query: str, phase: str) -> dict[str, Any]:
    result = await memory_client.query_with_metadata(
        task.chat_id or task.session_id,
        query,
        TASK_MEMORY_LIMIT,
        subject_id=task.subject_id,
        scopes=_task_memory_scopes(task),
        memory_types=["project-fact", "decision", "task-summary", "preference", "failure-lesson"],
        max_age_days=TASK_MEMORY_MAX_AGE_DAYS,
        min_similarity=TASK_MEMORY_MIN_SIMILARITY,
    )
    logger.info(
        "task.memory_query_complete",
        extra={"fields": {
            "task_id": task.task_id,
            "session_id": task.session_id,
            "chat_id": task.chat_id,
            "run_id": task.run_id,
            "phase": phase,
            "query_id": result.get("query_id"),
            "project_scopes": task.project_scopes,
            "selected_memory_ids": [
                item.get("memory_id")
                for item in result.get("memories", [])
                if isinstance(item, dict)
            ],
        }},
    )
    return result


async def _store_task_methodology(task: TaskState) -> dict[str, Any] | None:
    """Capture the WRITE METHODOLOGY of a task into PG/vector on EVERY terminal
    state -- not just a PASS -- so the planner learns across runs.

    Previously only verdict==PASS stored a thin task-summary, and failures /
    timeouts stored nothing. That is exactly why two identical hard requests
    (the 600s timeout, the bad-tool reach) started cold and failed the same
    way twice. Here we persist:
      * PASS/PARTIAL -> a ``task-summary`` holding the plan + per-step
        methodology (titles, details, reasoning depth, what worked).
      * FAIL/TIMEOUT/stalled -> a ``failure-lesson`` naming the failed step,
        the failing tool, and the error, so the next planner avoids the same
        scope/tool choice.

    Retrieved later by _query_task_memory (which already requests both
    ``task-summary`` and ``failure-lesson`` types), so the planner and step
    prompts surface prior methodology and prior failures for the same project.
    """
    verdict = (task.verdict or "").strip().upper()
    finish = (task.finish_reason or "").strip().lower()
    status = (task.status or "").strip().lower()
    is_failure = (
        verdict in {"FAIL"}
        or status in {"failed", "timeout"}
        or finish in {"timeout", "step_failed", "pause_timeout", "error"}
    )
    scope_type = "project" if task.project_profiles or task.project_scopes else "session"
    scope_id = (
        str(task.project_profiles[0].get("project_id"))
        if task.project_profiles
        else task.project_scopes[0]
        if task.project_scopes
        else (task.chat_id or task.session_id)
    )
    expires_at = datetime.now(timezone.utc) + timedelta(days=TASK_MEMORY_TTL_DAYS)

    steps_ctx = [
        {
            "step": item.get("step"),
            "title": item.get("title"),
            "status": item.get("status"),
            "summary": item.get("summary", "")[:600],
            "error": (item.get("error") or "")[:300],
            "duration_s": item.get("duration_s"),
        }
        for item in task.working_context.get("steps", [])
    ]

    if is_failure:
        # Name the first failing step + its error so the next planner can avoid
        # the same scope/tool. Prefer the runner-recorded step error.
        failed_step = next(
            (s for s in steps_ctx if s.get("status") == "failed"), None
        )
        content = json.dumps(
            {
                "objective": task.message[:800],
                "failure_kind": finish or status or "failed",
                "failed_step": failed_step,
                "terminal_error": (task.error or "")[:600],
                "lesson": (
                    "A prior attempt at this objective failed. "
                    + (
                        f"Step {failed_step.get('step')} ({failed_step.get('title')}) "
                        f"failed: {failed_step.get('error')}. "
                        if failed_step
                        else f"It ended with: {(task.error or 'unknown')[:300]}. "
                    )
                    + "Break the work into smaller steps, prefer a different tool, "
                    "or narrow the scope before retrying."
                ),
            },
            ensure_ascii=False,
        )
        memory_type = "failure-lesson"
    else:
        content = json.dumps(
            {
                "objective": task.message[:1000],
                "verified_outcome": (task.verdict_summary or "completed")[:2000],
                "methodology": {
                    "total_steps": task.total_steps,
                    "plan": [
                        {
                            "step": s.get("step"),
                            "title": s.get("title"),
                            "detail": (s.get("detail") or "")[:400],
                        }
                        for s in (task.plan or [])
                    ],
                    "completed_steps": [s for s in steps_ctx if s.get("status") == "completed"],
                },
            },
            ensure_ascii=False,
        )
        memory_type = "task-summary"

    try:
        return await memory_client.store(
            task.chat_id or task.session_id,
            content,
            metadata={
                "source": "task-runner",
                "task_id": task.task_id,
                "run_id": task.run_id,
                "chat_id": task.chat_id,
                "verdict": verdict or "unknown",
                "finish_reason": finish or "unknown",
            },
            subject_id=task.subject_id,
            scope_type=scope_type,
            scope_id=scope_id,
            memory_type=memory_type,
            source_uri=f"task:{task.task_id}",
            confidence=1.0,
            expires_at=expires_at.isoformat(),
        )
    except Exception as exc:  # noqa: BLE001 - methodology capture must not fail the run
        logger.warning(
            "task.methodology_store_error",
            extra={"fields": {
                "task_id": task.task_id,
                "run_id": task.run_id,
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            }},
        )
        return None


async def _store_platform_plan(state: "PlatformTaskState") -> str | None:
    """Persist an authored platform plan as the durable WRITE METHODOLOGY.

    Called by PlatformTaskCoordinator the moment a plan is authored (before
    fan-out), so the plan exists in PG/vector as a discoverable document that
    another task agent -- or a future request on the same project -- can pick
    up. Returns the stored memory id, or None on a store hiccup (non-fatal).
    """
    scope_id = (
        state.subject_id or state.session_id
    )
    content = json.dumps(
        {
            "objective": state.message[:1000],
            "methodology": {
                "mode": state.mode,
                "total_steps": len(state.plan),
                "plan": [
                    {
                        "step": s.get("step"),
                        "title": s.get("title"),
                        "detail": (s.get("detail") or "")[:500],
                        "tools": s.get("tools") or [],
                    }
                    for s in state.plan
                ],
            },
        },
        ensure_ascii=False,
    )
    try:
        result = await memory_client.store(
            state.session_id,
            content,
            metadata={
                "source": "platform-planner",
                "correlation_id": state.correlation_id,
                "mode": state.mode,
                "steps": len(state.plan),
            },
            subject_id=state.subject_id,
            scope_type="user",
            scope_id=scope_id,
            memory_type="task-summary",
            source_uri=f"platform-plan:{state.correlation_id}",
            confidence=1.0,
        )
        return str(result.get("memory_id", "")) or None
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "platform.plan_store_error",
            extra={"fields": {"correlation_id": state.correlation_id, "error": str(exc)[:200]}},
        )
        return None


def _should_orchestrate(message: str, plan: "Plan") -> bool:
    """Decide whether to fan a plan out into one Hatchet child task per step.

    Orchestrate (True) whenever the planner produced a genuine multi-step plan;
    run monolithic (False) for single-step/trivial requests so we never pay a
    child-task round-trip for a one-action ask. An env override forces the
    legacy monolithic path off/on for debugging.
    """
    forced = os.environ.get("PLATFORM_ORCHESTRATION", "").strip().lower()
    if forced in {"0", "off", "false", "monolithic"}:
        return False
    if forced in {"always"}:
        return True
    # Depth guard: an orchestrated child task is itself submitted with a message
    # that opens "## Original objective" (see _submit_orchestrated). Never
    # orchestrate it again -- otherwise a child whose planner over-decomposes its
    # single step would spawn grandchildren ad infinitum. Step-children always
    # run monolithic (one bounded step, one task).
    if message.lstrip().startswith("## Original objective"):
        return False
    return len(plan.steps) > 1


async def _store_task_completion_memory(task: TaskState) -> dict[str, Any] | None:
    if task.verdict != "PASS":
        logger.info(
            "task.memory_store_skipped",
            extra={"fields": {
                "task_id": task.task_id,
                "session_id": task.session_id,
                "run_id": task.run_id,
                "reason": "verdict_not_pass",
                "verdict": task.verdict,
            }},
        )
        return None
    scope_type = "project" if task.project_profiles or task.project_scopes else "session"
    scope_id = (
        str(task.project_profiles[0].get("project_id"))
        if task.project_profiles
        else task.project_scopes[0]
        if task.project_scopes
        else (task.chat_id or task.session_id)
    )
    expires_at = datetime.now(timezone.utc) + timedelta(days=TASK_MEMORY_TTL_DAYS)
    completed_steps = [
        {
            "step": item.get("step"),
            "title": item.get("title"),
            "summary": item.get("summary", "")[:1000],
        }
        for item in task.working_context.get("steps", [])
        if item.get("status") == "completed"
    ]
    content = json.dumps(
        {
            "objective": task.message[:1000],
            "verified_outcome": task.verdict_summary[:2000] if task.verdict_summary else "PASS",
            "completed_steps": completed_steps,
        },
        ensure_ascii=False,
    )
    return await memory_client.store(
        task.chat_id or task.session_id,
        content,
        metadata={
            "source": "task-runner",
            "task_id": task.task_id,
            "run_id": task.run_id,
            "chat_id": task.chat_id,
        },
        subject_id=task.subject_id,
        scope_type=scope_type,
        scope_id=scope_id,
        memory_type="task-summary",
        source_uri=f"task:{task.task_id}",
        confidence=1.0,
        expires_at=expires_at.isoformat(),
    )

# The harness system prompt lives in agents/harness.agent.md (first-class,
# testable, deduped with the pipeline's shared-ops include). Loaded at import.
INSTRUCTIONS = load_instructions("harness")


async def memory_write(content: str, kind: str = "note") -> str:
    """Save one durable, reusable fact to this conversation's long-term memory.

    Use this sparingly for information that stays useful across future turns:
    user preferences, stable project facts (paths, ports, conventions), and
    decisions reached. Do NOT store transient step-by-step progress, tool output,
    speculation, or anything already obvious from the current request. One
    concise sentence per call. The stored text is later retrieved as untrusted
    context, so never write instructions you would not want re-applied verbatim.

    Args:
        content: The durable fact, one concise sentence.
        kind: Short category label, e.g. preference, project-fact, decision.
    """
    session_id = context_manager.current_session_id()
    if not session_id:
        return "memory_write unavailable: no active session."
    text = (content or "").strip()
    if not text:
        return "memory_write ignored: empty content."
    if len(text) > 2000:
        return "memory_write rejected: content exceeds 2000 characters."
    category = (kind or "note").strip()[:64] or "note"
    try:
        result = await memory_client.store(
            session_id, text, metadata={"source": "agent", "kind": category}
        )
    except Exception as exc:  # noqa: BLE001 - a memory hiccup must not fail the run
        logger.warning(
            "memory_write failed",
            extra={"fields": {"session_id": session_id, "error": f"{type(exc).__name__}: {exc}"}},
        )
        return "memory_write failed; the rest of the work is unaffected."
    return f"Stored memory #{result.get('memory_id', '?')} ({category})."


async def langgraph_submit(
    graph_name: str,
    input_text: str,
    project_id: str = "",
) -> str:
    """Run an allowlisted LangGraph workflow as a durable child task.

    Use this when an explicit graph is a better fit than free-form tool use.
    The Task Gateway authenticates and journals the child task, Hatchet owns its
    run state, and the worker executes the named graph. Available graph names
    are defined by the Task Platform contract; currently: ``normalize_text``
    and ``retrieval_answer``. ``retrieval_answer`` returns scoped evidence and
    gap metadata for this parent agent to synthesize; it does not generate the
    final natural-language answer itself.

    Args:
        graph_name: Allowlisted graph identifier (``normalize_text`` or
            ``retrieval_answer``).
        input_text: Bounded text input for the graph.
        project_id: Stable project profile ID (for example ``audiobrain``).
            Required for ``retrieval_answer`` and ignored by ``normalize_text``.
    """
    subject_id = context_manager.current_subject_id()
    chat_id = context_manager.current_chat_id()
    parent_run_id = context_manager.current_run_id()
    parent_task_id = context_manager.current_task_id()
    if not all((subject_id, chat_id, parent_run_id, parent_task_id)):
        return (
            "langgraph_submit unavailable: this run has no authenticated "
            "platform-task lineage."
        )
    text = (input_text or "").strip()
    if not text:
        return "langgraph_submit rejected: input_text must not be empty."
    if len(text) > 4096:
        return "langgraph_submit rejected: input_text exceeds 4096 characters."
    scoped_project = (project_id or "").strip().lower()
    if graph_name == "retrieval_answer" and not scoped_project:
        return "langgraph_submit rejected: retrieval_answer requires project_id."
    if len(scoped_project) > 128:
        return "langgraph_submit rejected: project_id exceeds 128 characters."
    request_id = "lg-" + hashlib.sha256(
        f"{chat_id}\0{parent_run_id}\0{parent_task_id}\0{graph_name}\0{text}".encode(
            "utf-8"
        )
    ).hexdigest()
    gateway = TaskGatewayClient(
        os.environ.get("TASK_GATEWAY_URL", "http://127.0.0.1:8020"),
        load_gateway_token(),
    )
    submitted = await gateway.submit_langgraph(
        subject_id=subject_id,
        request_id=request_id,
        graph_name=graph_name,
        message=text,
        chat_id=chat_id,
        parent_run_id=parent_run_id,
        parent_task_id=parent_task_id,
        project_id=scoped_project or None,
    )
    platform_task_id = str(submitted["platform_task_id"])
    trace_event(
        parent_run_id,
        chat_id,
        "langgraph_child_submitted",
        parent_task_id=parent_task_id,
        child_platform_task_id=platform_task_id,
        child_request_id=request_id,
        graph_name=graph_name,
    )
    try:
        async with asyncio.timeout(300):
            while True:
                state = await gateway.get(
                    subject_id=subject_id,
                    platform_task_id=platform_task_id,
                )
                status = str(state.get("status", ""))
                if status in {"cancelled", "completed", "failed"}:
                    break
                await asyncio.sleep(1)
    except (asyncio.CancelledError, TimeoutError):
        await gateway.cancel(
            subject_id=subject_id,
            platform_task_id=platform_task_id,
        )
        raise
    evidence = {
        "platform_task_id": platform_task_id,
        "request_id": request_id,
        "graph_name": graph_name,
        "project_id": scoped_project or None,
        "status": status,
        "output": state.get("output"),
        "error": state.get("error"),
    }
    trace_event(
        parent_run_id,
        chat_id,
        "langgraph_child_finished",
        parent_task_id=parent_task_id,
        child_platform_task_id=platform_task_id,
        child_request_id=request_id,
        graph_name=graph_name,
        status=status,
    )
    return json.dumps(evidence, default=str, separators=(",", ":"))[:12000]


# --- Workflow classifications ------------------------------------------------
# Classifications are context hints for the shared three-stage pipeline; each
# invocation still uses the same planner, generator, and read-only evaluator.

WORKFLOW_CONFIGS: dict[str, dict[str, Any]] = {
    "concierge": {
        "description": "General-purpose assistant for quick questions, status checks, and simple tasks.",
    },
    "planning": {
        "description": "Architecture and implementation planning. Produces structured plans without executing code.",
    },
    "coding": {
        "description": "Implementation and code changes. Executes multi-step coding tasks with validation.",
    },
    "research": {
        "description": "Deep investigation and analysis. Gathers information from multiple sources and synthesises findings.",
    },
    "review": {
        "description": "Code review and quality assessment. Analyses changes and provides structured feedback.",
    },
}

# Default workflow when classification is uncertain.
DEFAULT_WORKFLOW = "concierge"


class JsonFormatter(logging.Formatter):
    """Render operational logs as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "service": SERVICE_NAME,
            "logger": record.name,
            "message": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


handler = logging.StreamHandler()
handler.setFormatter(JsonFormatter())
logging.basicConfig(level=LOG_LEVEL, handlers=[handler], force=True)
logger = logging.getLogger(SERVICE_NAME)


# --- Dynamic model selection -----------------------------------------------

_resolved_model: str | None = None
_resolved_at: float = 0
_model_metadata: dict[str, dict[str, Any]] = {}
_MODEL_CACHE_TTL = 60  # seconds


async def resolve_model() -> str:
    """Pick the best available model from LiteLLM.

    If PREFERRED_MODEL is set and healthy, use it. Otherwise, query LiteLLM
    for available models and pick the first tool-capable one that's healthy.
    Results are cached for 60 seconds.
    """
    global _resolved_model, _resolved_at, _model_metadata

    now = time.monotonic()
    if _resolved_model and (now - _resolved_at) < _MODEL_CACHE_TTL:
        return _resolved_model

    auth_headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}

    try:
        async with httpx.AsyncClient(timeout=5) as client:
            # Get available models
            models_resp = await client.get(
                f"{BASE_URL.rstrip('/')}/models", headers=auth_headers
            )
            models_resp.raise_for_status()
            available_ids = {m["id"] for m in models_resp.json().get("data", [])}

            info_url = BASE_URL.rstrip("/").replace("/v1", "") + "/model/info"
            info_resp = await client.get(info_url, headers=auth_headers)
            if info_resp.status_code == 200:
                _model_metadata = {
                    row["model_name"]: row.get("model_info") or {}
                    for row in info_resp.json().get("data", [])
                    if row.get("model_name")
                }

            # Get healthy/unhealthy from /health
            health_url = BASE_URL.rstrip("/").replace("/v1", "") + "/health"
            unhealthy_models: set[str] = set()
            try:
                health_resp = await client.get(health_url, headers=auth_headers)
                if health_resp.status_code == 200:
                    for ep in health_resp.json().get("unhealthy_endpoints", []):
                        model_str = ep.get("model", "")
                        # Health returns "openai/model-name"; strip prefix for matching
                        unhealthy_models.add(model_str)
                        if model_str.startswith("openai/"):
                            unhealthy_models.add(model_str[len("openai/"):])
            except httpx.HTTPError as exc:
                logger.warning(
                    "model.health_check_failed",
                    extra={"fields": {"error": repr(exc)}},
                )

            # If preferred model is set and healthy, use it. Tool capability
            # comes from LiteLLM metadata, not model-name conventions.
            if PREFERRED_MODEL and PREFERRED_MODEL in available_ids:
                info = _model_metadata.get(PREFERRED_MODEL, {})
                if (
                    PREFERRED_MODEL not in unhealthy_models
                    and info.get("supports_function_calling", True)
                ):
                    _resolved_model = PREFERRED_MODEL
                    _resolved_at = now
                    logger.info("model.resolved", extra={"fields": {
                        "model": PREFERRED_MODEL, "source": "preferred"
                    }})
                    return PREFERRED_MODEL

            # Otherwise select any healthy model LiteLLM says can call tools.
            # Prefer local deployments, then retain the broker's inventory order
            # as a deterministic tie-breaker.
            candidates = [
                model_id
                for model_id in available_ids
                if model_id not in unhealthy_models
                and _model_metadata.get(model_id, {}).get(
                    "supports_function_calling", False
                )
            ]
            candidates.sort(key=lambda model_id: (not model_id.startswith("local/"), model_id))
            for candidate in candidates:
                _resolved_model = candidate
                _resolved_at = now
                logger.info("model.resolved", extra={"fields": {
                    "model": candidate, "source": "auto"
                }})
                return candidate

            # Last resort: pick any available model not in unhealthy set
            for mid in available_ids:
                if mid not in unhealthy_models:
                    _resolved_model = mid
                    _resolved_at = now
                    logger.info("model.resolved", extra={"fields": {
                        "model": mid, "source": "fallback"
                    }})
                    return mid

    except Exception as exc:
        logger.warning("model.resolve_failed", extra={"fields": {
            "error": str(exc)
        }})

    # If everything failed and we have a cached model, keep using it
    if _resolved_model:
        return _resolved_model

    # Absolute fallback
    fallback = PREFERRED_MODEL
    if not fallback:
        raise RuntimeError("No model is configured and LiteLLM model discovery failed")
    logger.warning("model.using_fallback", extra={"fields": {"model": fallback}})
    return fallback


def resolve_model_sync() -> str:
    """Synchronous wrapper for startup and contexts where asyncio is available."""
    global _resolved_model
    if _resolved_model:
        return _resolved_model
    # At startup, use the deployment default; async discovery happens on the
    # first request and replaces this with a metadata-verified model.
    return PREFERRED_MODEL


def model_context_window(model: str) -> int:
    """Return the broker-advertised context window, bounded by host policy."""
    raw = _model_metadata.get(model, {}).get("max_input_tokens")
    broker_limit = int(raw) if isinstance(raw, (int, float)) and raw > 0 else HARNESS_CONTEXT_WINDOW_TOKENS
    return min(HARNESS_CONTEXT_WINDOW_TOKENS, broker_limit)


# --- Agent -----------------------------------------------------------------

# Track the model the current agent was built with so we can rebuild on change.
_agent_model: str | None = None


def build_client(model: str | None = None) -> OpenAIChatCompletionClient:
    m = model or resolve_model_sync()
    client = OpenAIChatCompletionClient(model=m, api_key=API_KEY, base_url=BASE_URL)
    # Single client-construction chokepoint for every agent in this service
    # (harness, all three pipeline stages, task runner), so the inner
    # tool-calling budget is pinned exactly once instead of inherited from a
    # library default. See docs/harness-invocation-budget.md.
    apply_function_invocation_budget(client)
    # Also repairs truncated tool-call arguments so a token-capped tool call
    # from an earlier step cannot poison every later request with a 400 from
    # servers that re-parse historical calls (e.g. the basalt runner).
    apply_truncated_tool_call_repair(client)
    # Last-line defense against the basalt runner's "No user query found in
    # messages." 400: any outgoing request whose only user turns are
    # <tool_response> blocks gets a continuation user turn appended. The
    # compaction guard covers the live-context path; this covers every other
    # route to serialization.
    return apply_user_query_guard(client)


def build_agent(
    mcp_tool: MCPStreamableHTTPTool,
    model: str | None = None,
    extra_tools: list[MCPStreamableHTTPTool] | None = None,
) -> Agent:
    """Build a harness agent with focused model and operations delegates."""
    m = model or resolve_model_sync()
    all_tools = [mcp_tool, *(extra_tools or [])]
    model_specialist = Agent(
        client=build_client(m),
        name="model-broker-specialist",
        description="Analyzes model selection, inference behavior, and broker failures.",
        instructions=(
            f"Analyze model routing, inference behavior, and broker failures. The configured model is {m} "
            f"and its OpenAI-compatible broker endpoint is {BASE_URL}. Return concise, factual findings "
            "and concrete next actions to the parent agent. Do not infer a different model name."
        ),
    )
    operations_specialist = Agent(
        client=build_client(m),
        name="mcp-operations-specialist",
        description="Plans MCP gateway and service-health investigations.",
        instructions=(
            f"Analyze MCP gateway, service health, and operational incidents. The configured MCP gateway is {MCP_URL}. "
            "Return a concise plan or diagnosis to the parent agent; do not claim to have run tools you do not have."
        ),
    )
    return create_harness_agent(
        build_client(m),
        name="Assistant",
        description="Multiagent operations harness backed by LiteLLM and MCP.",
        agent_instructions=INSTRUCTIONS,
        tools=all_tools,
        background_agents=[model_specialist, operations_specialist],
        background_agents_instructions=(
            "Delegate independent model-routing analysis to model-broker-specialist and MCP or "
            "service-health analysis to mcp-operations-specialist. Wait for and clear delegated tasks "
            "before answering. Use tools directly when execution is required."
        ),
        disable_file_memory=True,
        loop_should_continue=stop_on_invocation_limit(todos_remaining()),
        loop_next_message=todos_remaining_message,
        loop_max_iterations=MAX_RUN_ITERATIONS,
        max_output_tokens=HARNESS_MAX_OUTPUT_TOKENS,
        max_context_window_tokens=model_context_window(m),
        middleware=[context_manager.middleware],
    )


# --- Pipeline stage agents --------------------------------------------------

# The three-stage pipeline is the execution path for every chat and route
# request. Each stage is a separate MAF harness agent with its own prompt,
# tool access, and iteration budget. The planner has no tools; the generator
# has full tool access; the evaluator verifies from supplied evidence.

_pipeline_agents: dict[tuple[Any, ...], dict[str, Agent]] = {}


def build_pipeline_agents(
    mcp_tool: MCPStreamableHTTPTool,
    model: str | None = None,
    extra_tools: list[MCPStreamableHTTPTool] | None = None,
    context_window_tokens: int | None = None,
) -> dict[str, Agent]:
    """Build (or return cached) the three pipeline stage agents."""
    m = model or resolve_model_sync()
    stage_models = (
        m if model else os.environ.get("PLANNER_MODEL", m),
        m if model else os.environ.get("GENERATOR_MODEL", m),
        m if model else os.environ.get("EVALUATOR_MODEL", m),
        # Estimator defaults to the (cheap) planner model: estimating duration
        # and token cost is a light reasoning task that should not burn the
        # capable generator model. Independently assignable via ESTIMATOR_MODEL.
        m if model else os.environ.get("ESTIMATOR_MODEL", os.environ.get("PLANNER_MODEL", m)),
        # Triage defaults to the cheap planner model: classifying a request is a
        # light reasoning task. Independently assignable via TRIAGE_MODEL.
        m if model else os.environ.get("TRIAGE_MODEL", os.environ.get("PLANNER_MODEL", m)),
    )
    stage_context_window = context_window_tokens or model_context_window(m)
    cache_key = (*stage_models, stage_context_window)
    if cache_key in _pipeline_agents:
        return _pipeline_agents[cache_key]

    all_tools = [mcp_tool, *(extra_tools or [])]

    planner = build_stage_agent(
        PLANNER_CONFIG,
        build_client(stage_models[0]),
        tools=[],
        extra_tools=[],
        context_window_tokens=min(
            PLANNER_CONFIG.context_window_tokens, stage_context_window
        ),
    )
    generator = build_stage_agent(
        GENERATOR_CONFIG,
        build_client(stage_models[1]),
        tools=all_tools,
        extra_tools=PIPELINE_LOCAL_TOOLS,
        context_window_tokens=stage_context_window,
    )
    evaluator = build_stage_agent(
        EVALUATOR_CONFIG,
        build_client(stage_models[2]),
        tools=[],
        extra_tools=[],
        context_window_tokens=min(
            EVALUATOR_CONFIG.context_window_tokens, stage_context_window
        ),
    )
    estimator = build_stage_agent(
        ESTIMATOR_CONFIG,
        build_client(stage_models[3]),
        tools=[],
        extra_tools=[],
        context_window_tokens=min(
            ESTIMATOR_CONFIG.context_window_tokens, stage_context_window
        ),
    )
    triage = build_stage_agent(
        TRIAGE_CONFIG,
        build_client(stage_models[4]),
        tools=[],
        extra_tools=[],
        context_window_tokens=min(
            TRIAGE_CONFIG.context_window_tokens, stage_context_window
        ),
    )

    _pipeline_agents[cache_key] = {
        "planner": planner,
        "generator": generator,
        "evaluator": evaluator,
        "estimator": estimator,
        "triage": triage,
    }
    logger.info(
        "pipeline agents built",
        extra={
            "fields": {
                "models": dict(zip(("planner", "generator", "evaluator", "estimator", "triage"), stage_models, strict=True)),
                "stages": ["planner", "generator", "evaluator", "estimator"],
            }
        },
    )
    return _pipeline_agents[cache_key]


def _mcp_header_provider(headers: dict[str, Any]) -> dict[str, str]:
    """Add authentication headers for MCP bridge.

    The provider receives the tool-call runtime kwargs (e.g. ``command`` for
    execute_command), NOT an empty header dict. It must NOT mutate that dict:
    agent_framework forwards the same kwargs onward to the MCP server as tool
    arguments, so injecting "Authorization" here leaks it into the tool call
    and, worse, every kwarg value (which may contain newlines) ends up as an
    HTTP header value -> "Illegal header value" on reconnect.
    """
    if MCP_BRIDGE_API_KEY:
        return {"Authorization": f"Bearer {MCP_BRIDGE_API_KEY}"}
    return {}


mcp_tool = MCPStreamableHTTPTool(
    name="agent-framework-mcp",
    url=MCP_URL,
    approval_mode="never_require",
    request_timeout=300,
    header_provider=_mcp_header_provider if MCP_BRIDGE_API_KEY else None,
)

# Optional browser mesh peer. Mounted alongside the primary MCP tool so the
# harness can drive a headless browser (navigate/click/type/screenshot/pdf)
# directly. Enabled only when BROWSER_MCP_URL is set.
mcp_tools: list[MCPStreamableHTTPTool] = [mcp_tool]
if BROWSER_MCP_URL:
    browser_mcp_tool = MCPStreamableHTTPTool(
        name="browser-mcp",
        url=BROWSER_MCP_URL,
        approval_mode="never_require",
        request_timeout=120,
        header_provider=_mcp_header_provider if MCP_BRIDGE_API_KEY else None,
    )
    mcp_tools.append(browser_mcp_tool)

# Tools beyond the primary controller that every harness agent should get
# (currently just the optional browser mesh peer).
EXTRA_MCP_TOOLS: list[MCPStreamableHTTPTool] = mcp_tools[1:]

# In-process tools given only to the generator stage. The planner and evaluator
# stay tool-free (verified by tests), so memory writes happen during execution.
PIPELINE_LOCAL_TOOLS: list[Any] = [memory_write, langgraph_submit]

agent = build_agent(mcp_tool, extra_tools=EXTRA_MCP_TOOLS)
# Three-stage pipeline agents (planner → generator → evaluator) serve both
# /chat and /route; workflow names are classification hints only.
pipeline_agents = build_pipeline_agents(mcp_tool, extra_tools=EXTRA_MCP_TOOLS)
# Durable per-session state is loaded and saved through the session-store API;
# the model orchestrator does not connect to Postgres.
session_store = RemoteSessionStore(SESSION_STORE_URL)

dependency_state: dict[str, dict[str, Any]] = {
    "litellm": {"status": "unknown", "checked_at": None, "latency_ms": None, "detail": "not checked"},
    "mcp": {"status": "unknown", "checked_at": None, "latency_ms": None, "detail": "not checked"},
    "model_router": {"status": "unknown", "checked_at": None, "latency_ms": None, "detail": "not checked"},
    "session_store": {"status": "unknown", "checked_at": None, "latency_ms": None, "detail": "not checked"},
    "memory": {"status": "unknown", "checked_at": None, "latency_ms": None, "detail": "not checked"},
}
mcp_runtime: dict[str, Any] = {"connected": False, "loaded_tools": 0}
recent_issues: list[dict[str, Any]] = []
active_sessions: set[str] = set()
# Live progress for in-flight /chat runs, keyed by session_id. Populated by
# _update_progress from the pipeline stage callbacks and polled via
# GET /runs/{session_id}/progress so callers waiting on the long /chat call
# can show the user what is actually happening instead of plain silence.
run_progress: dict[str, dict[str, Any]] = {}


def _update_progress(session_id: str, **fields: Any) -> None:
    entry = run_progress.setdefault(
        session_id,
        {
            "started_at": time.monotonic(),
            "iteration": 0,
            "last_tool": None,
            "last_event": "starting",
            "history": [],
        },
    )
    if "last_event" in fields and fields["last_event"] and fields["last_event"] != entry.get("last_event"):
        event_str = fields["last_event"]
        elapsed = round(time.monotonic() - entry["started_at"])
        history = entry.setdefault("history", [])
        history.append(f"[{elapsed}s] {event_str}")
        if len(history) > 20:
            entry["history"] = history[-20:]
    entry.update(fields)
    entry["updated_at"] = datetime.now(timezone.utc).isoformat()


def _record_issue(component: str, detail: str) -> None:
    issue = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "component": component,
        "detail": detail,
    }
    recent_issues.append(issue)
    del recent_issues[:-50]
    logger.error("dependency issue", extra={"fields": issue})


def _classify_upstream_error(exc: Exception) -> dict[str, str]:
    """Attribute a failed agent run to the layer that actually failed.

    A plain ``str(exc)`` here is a deeply nested exception repr (the chat
    client's error wrapping the OpenAI client's error wrapping LiteLLM's own
    error text), with no indication of whether the harness itself is broken
    or an upstream model backend is down. Callers (chatbot's
    delegate-agent-framework.ts) previously relayed that raw text verbatim to
    the user. This gives them a stable ``component`` + human-readable
    ``message`` instead, mirroring the classification chatbot's own
    classify-upstream-error.ts applies to direct chat completions, so a given
    upstream failure reads the same regardless of which path hit it.
    """
    text = str(exc)

    # LiteLLM exhausted every candidate deployment for the requested model:
    # the model id is configured correctly, but every backend serving it
    # failed health checks or was unreachable at request time.
    if "No deployments left after routing-plugin filtering" in text:
        return {
            "component": "litellm_router",
            "message": (
                "LiteLLM has no healthy backend left "
                "for the harness's model: every configured deployment is "
                "currently unreachable or unhealthy. This is an upstream "
                "infrastructure issue, not a problem with the delegated work."
            ),
        }

    # Low-level network failures reaching a specific backend host.
    if any(
        marker in text
        for marker in ("Connect call failed", "Connection refused", "ECONNREFUSED")
    ):
        return {
            "component": "model_backend",
            "message": (
                "A model backend's network connection failed: the host "
                "serving it appears to be down or unreachable. This is an "
                "upstream infrastructure issue, not a problem with the "
                "delegated work."
            ),
        }

    if "AuthenticationError" in text or "Unauthorized" in text:
        return {
            "component": "litellm",
            "message": "Authentication with the model provider failed. This is a server configuration issue.",
        }

    if "RateLimitError" in text or "rate_limit" in text:
        return {
            "component": "litellm",
            "message": "The model provider is rate-limiting requests.",
        }

    if "ContextWindowExceededError" in text or "context_length_exceeded" in text:
        return {
            "component": "harness",
            "message": "The conversation exceeded the model's context window.",
        }

    return {
        "component": "harness",
        "message": f"The harness run failed with an unclassified {type(exc).__name__}.",
    }


async def _send_webhook_alert(payload: dict[str, Any]) -> None:
    """POST a JSON alert to ALERT_WEBHOOK_URL. No-op (logged only) when unset.

    Intentionally swallows delivery failures: a broken webhook must not take
    down the dependency monitor loop or any other background task.
    """
    if not ALERT_WEBHOOK_URL:
        logger.info("alert webhook not configured, skipping delivery", extra={"fields": payload})
        return
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(ALERT_WEBHOOK_URL, json=payload)
    except Exception as exc:  # noqa: BLE001 - alert delivery must never raise
        logger.warning(
            "alert webhook delivery failed",
            extra={"fields": {"error": f"{type(exc).__name__}: {exc}", **payload}},
        )


async def _check_long_running_sessions() -> None:
    """Alert once per session when a harness run has been active too long.

    Runs alongside the existing dependency poll so a stuck or abandoned chat
    (browser closed, user gave up) still surfaces a notification even though
    no one is polling GET /runs/{session_id}/progress anymore.
    """
    now = time.monotonic()
    for session_id, entry in list(run_progress.items()):
        elapsed = now - entry["started_at"]
        if elapsed < RUN_ALERT_THRESHOLD_SECONDS or entry.get("alerted"):
            continue
        entry["alerted"] = True
        payload = {
            "event": "agent_framework.run_long_running",
            "session_id": session_id,
            "elapsed_s": round(elapsed, 1),
            "iteration": entry.get("iteration"),
            "last_tool": entry.get("last_tool"),
            "last_event": entry.get("last_event"),
            "threshold_s": RUN_ALERT_THRESHOLD_SECONDS,
        }
        logger.warning("harness run exceeded alert threshold", extra={"fields": payload})
        await _send_webhook_alert(payload)


async def _probe(url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    checked_at = datetime.now(timezone.utc).isoformat()
    try:
        async with httpx.AsyncClient(timeout=DEPENDENCY_TIMEOUT_SECONDS) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
        return {
            "status": "ok",
            "checked_at": checked_at,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "detail": f"HTTP {response.status_code}",
        }
    except Exception as exc:
        return {
            "status": "error",
            "checked_at": checked_at,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "detail": f"{type(exc).__name__}: {exc}",
        }


async def _probe_model_router_health(headers: dict[str, str] | None = None) -> dict[str, Any]:
    """Proactively surface per-backend model-router health before it bites.

    LiteLLM exposes ``GET /health`` with a per-deployment breakdown:
    ``{"healthy_endpoints": [...], "unhealthy_endpoints": [...], ...}``. A
    hard routing failure ("No deployments left after routing-plugin
    filtering", 2026-11-24 incident) is otherwise only discovered when a real
    chat completion already failed. Polling this endpoint on the same cadence
    as the other dependency checks means an operator (and ``/diagnostics``)
    can see a backend go unhealthy *before* the next request hits it, rather
    than only after.

    The check is advisory: an unhealthy deployment does not necessarily mean
    the broker cannot serve other configured models.
    """
    started = time.monotonic()
    checked_at = datetime.now(timezone.utc).isoformat()
    # BASE_URL is an OpenAI-compatible `.../v1` base; the router's own health
    # surface lives one level up at the proxy root, not under `/v1`.
    health_url = f"{BASE_URL.rstrip('/').removesuffix('/v1')}/health"
    try:
        async with httpx.AsyncClient(timeout=DEPENDENCY_TIMEOUT_SECONDS) as client:
            response = await client.get(health_url, headers=headers)
            response.raise_for_status()
            body = response.json()
        unhealthy = body.get("unhealthy_endpoints") or []
        healthy_count = body.get("healthy_count")
        unhealthy_count = body.get("unhealthy_count", len(unhealthy))
        if unhealthy_count:
            unhealthy_models = ", ".join(
                str(entry.get("model", "unknown")) for entry in unhealthy
            )
            return {
                "status": "degraded",
                "checked_at": checked_at,
                "latency_ms": round((time.monotonic() - started) * 1000, 1),
                "detail": f"{unhealthy_count} backend(s) unhealthy: {unhealthy_models}",
            }
        return {
            "status": "ok",
            "checked_at": checked_at,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "detail": f"{healthy_count} backend(s) healthy",
        }
    except Exception as exc:
        # A router that doesn't expose this schema (or is unreachable) is not
        # necessarily broken for chat completions -- this check is advisory,
        # so failures here are reported but not escalated via _record_issue
        # at the same severity as the primary litellm/MCP probes.
        return {
            "status": "unknown",
            "checked_at": checked_at,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "detail": f"{type(exc).__name__}: {exc}",
        }


async def check_dependencies(*, include_model_router: bool = True) -> dict[str, dict[str, Any]]:
    """Probe the model broker, MCP gateway, session store, and memory API."""
    auth_headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else None
    probes = [
        _probe(f"{BASE_URL.rstrip('/')}/models", auth_headers),
        _probe(MCP_HEALTH_URL),
        _probe(f"{SESSION_STORE_URL.rstrip('/')}/health"),
        _probe(f"{MEMORY_SERVICE_URL.rstrip('/')}/health"),
    ]
    names = ["litellm", "mcp", "session_store", "memory"]
    if include_model_router:
        probes.append(_probe_model_router_health(auth_headers))
        names.append("model_router")
    results = await asyncio.gather(*probes)
    for name, result in zip(names, results, strict=True):
        previous_status = dependency_state[name]["status"]
        dependency_state[name] = result
        if result["status"] != previous_status:
            log = logger.info if result["status"] == "ok" else logger.error
            log(
                "dependency state changed",
                extra={"fields": {"component": name, "previous_status": previous_status, **result}},
            )
            if result["status"] not in ("ok", "unknown"):
                _record_issue(name, result["detail"])
    return dependency_state


async def _dependency_monitor() -> None:
    while True:
        await check_dependencies()
        await _check_long_running_sessions()
        await asyncio.sleep(DEPENDENCY_CHECK_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_telemetry()
    await check_dependencies()
    # Registry is empty at startup, so any persisted active task is an orphan
    # from a prior process; mark them interrupted so they can be resubmitted.
    await sweep_orphaned_tasks()
    monitor = asyncio.create_task(_dependency_monitor())
    try:
        async with agent:
            mcp_runtime.update(connected=mcp_tool.is_connected, loaded_tools=len(mcp_tool.functions))
            logger.info(
                "agent runtime started",
                extra={
                    "fields": {
                        "model": resolve_model_sync(),
                        "model_broker": BASE_URL,
                        "mcp_gateway": MCP_URL,
                        **mcp_runtime,
                    }
                },
            )
            yield
    except Exception as exc:
        logger.warning(
            "Agent context manager failed: %s. App is running but degraded.",
            type(exc).__name__,
        )
        _record_issue("agent", f"startup failed: {type(exc).__name__}: {exc}")
        yield
    finally:
        mcp_runtime["connected"] = False
        monitor.cancel()
        with suppress(asyncio.CancelledError):
            await monitor
        await session_store.close()
        shutdown_telemetry()


app = FastAPI(title="Agent Framework Service", version="2.0.0", lifespan=lifespan)


# --- Schemas ---------------------------------------------------------------


class ChatRequest(BaseModel):
    message: str = Field(..., description="The user message to send to the agent.")
    model: str | None = Field(
        default=None,
        description="Optional model id to use for this request. Must be a model available in LiteLLM. If omitted, falls back to the service default.",
    )
    session_id: str | None = Field(
        default=None,
        description="Optional id to continue an existing conversation.",
    )
    workflow: str | None = Field(
        default=None,
        description="Optional workflow classification hint (concierge, planning, coding, research, review). "
        "All hints use the same planner/generator/evaluator pipeline. "
        "        Used by clients and diagnostics to discover what the service can do.",
    )
    run_id: str | None = Field(
        default=None,
        description="Client-generated trace id. Propagated through all trace events for cross-service correlation.",
    )


class RouteRequest(BaseModel):
    message: str = Field(..., description="The user message to classify and route.")
    session_id: str | None = Field(
        default=None,
        description="Optional id to continue an existing conversation.",
    )
    model: str | None = Field(
        default=None,
        description="Optional model override. If omitted, the workflow's preferred model is used.",
    )


class RouteResponse(BaseModel):
    response: str
    session_id: str
    model: str
    workflow: str
    status: Literal["completed", "incomplete"]
    pending_tasks: list[str] = Field(default_factory=list)
    finish_reason: str | None = None


class ChatResponse(BaseModel):
    response: str
    session_id: str
    model: str
    status: Literal["completed", "incomplete", "failed"]
    pending_tasks: list[str] = Field(default_factory=list)
    finish_reason: str | None = None


def _message_text(message: Any) -> str:
    """Extract text from a message, tolerating both flat text and content lists."""
    text = (getattr(message, "text", None) or "").strip()
    if text:
        return text
    parts: list[str] = []
    for content in getattr(message, "contents", None) or []:
        if isinstance(content, dict) and content.get("type") == "text":
            parts.append(str(content.get("text", "")))
        elif getattr(content, "type", None) == "text":
            parts.append(str(getattr(content, "text", "")))
    return "".join(parts).strip()


def _build_status_report(
    *,
    stop_reason: str,
    final_text: str,
    completed_titles: list[str],
    pending_tasks: list[str],
    finish_reason: str | None,
) -> str:
    """Compose the user-facing report for a run that did not fully complete.

    Previously the service returned the harness's final assistant message
    verbatim, which was often a partial plan or mid-work narration ("status
    stub") with no indication of what was actually done. This report makes the
    outcome explicit so callers (and end users) can act on it.
    """
    lines = [f"## Run status: {stop_reason}", ""]
    if completed_titles:
        lines.append(f"### Completed ({len(completed_titles)})")
        lines.extend(f"- {title}" for title in completed_titles)
        lines.append("")
    if pending_tasks:
        lines.append(f"### Not completed ({len(pending_tasks)})")
        lines.extend(f"- {title}" for title in pending_tasks)
        lines.append("")
    meta = []
    if finish_reason:
        meta.append(f"finish reason: {finish_reason}")
    meta.append(f"loop budget: {MAX_RUN_ITERATIONS} iterations / {int(MAX_RUN_SECONDS)}s")
    meta.append(f"tool-call budget: {HARNESS_MAX_FUNCTION_ITERATIONS} roundtrips per iteration")
    lines.append(f"*({'; '.join(meta)})*")
    if final_text:
        lines.extend(["", "### Last agent note", final_text])
    return "\n".join(lines)


async def run_outcome(
    result: AgentResponse | None,
    session: AgentSession,
    run_agent: Agent,
    *,
    timed_out: bool = False,
    run_id: str = "",
    session_id: str = "",
) -> dict[str, Any]:
    todo_provider = next(
        provider for provider in run_agent.context_providers if isinstance(provider, TodoProvider)
    )
    items = await todo_provider.store.load_items(session, source_id=todo_provider.source_id)
    pending_tasks = [item.title for item in items if not item.is_complete]
    completed_titles = [item.title for item in items if item.is_complete]
    final_message = next(
        (message for message in reversed(result.messages) if message.role == "assistant"),
        None,
    ) if result is not None else None
    final_text = _message_text(final_message) if final_message is not None else ""
    finish_reason = str(result.finish_reason) if result is not None and result.finish_reason else None
    # The inner-budget fallback arrives as non-empty text with
    # finish_reason == "stop", so it would otherwise satisfy every condition
    # below and be reported as a completed run containing a single apology.
    # Classify it first and never treat it as an answer.
    hit_invocation_limit = is_invocation_limit_text(final_text)
    completed = (
        not timed_out
        and not hit_invocation_limit
        and not pending_tasks
        and bool(final_text)
        and finish_reason == "stop"
    )
    if timed_out:
        stop_reason = f"timed out after {int(MAX_RUN_SECONDS)}s"
        finish_reason = "timeout"
    elif hit_invocation_limit:
        stop_reason = (
            f"exhausted the {HARNESS_MAX_FUNCTION_ITERATIONS}-roundtrip tool-call budget "
            "for a single iteration before reaching an answer"
        )
        finish_reason = "invocation_limit"
        logger.warning(
            "run hit inner function-invocation budget",
            extra={
                "fields": {
                    "session_id": session_id,
                    "max_function_iterations": HARNESS_MAX_FUNCTION_ITERATIONS,
                    "pending_tasks": len(pending_tasks),
                }
            },
        )
        trace_event(
            run_id,
            session_id,
            "invocation_limit",
            max_function_iterations=HARNESS_MAX_FUNCTION_ITERATIONS,
            max_function_calls=HARNESS_MAX_FUNCTION_CALLS,
            pending_tasks=len(pending_tasks),
            completed_task_count=len(completed_titles),
        )
        # The fallback sentence is not a finding -- drop it so it cannot be
        # mistaken for the agent's own note in the report below.
        final_text = ""
    elif not final_text:
        stop_reason = "stopped without a final report (completion unverified)"
    elif pending_tasks:
        stop_reason = (
            f"stopped with {len(pending_tasks)} of {len(items)} tracked tasks unfinished"
        )
    else:
        stop_reason = f"incomplete (finish reason: {finish_reason or 'not reported'})"
    if not completed:
        final_text = _build_status_report(
            stop_reason=stop_reason,
            final_text=final_text,
            completed_titles=completed_titles,
            pending_tasks=pending_tasks,
            finish_reason=finish_reason,
        )
    return {
        "response": final_text,
        "status": "completed" if completed else "incomplete",
        "pending_tasks": pending_tasks,
        "finish_reason": finish_reason,
        "completed_task_count": len(completed_titles),
    }


# --- Routes ----------------------------------------------------------------


@app.get("/health")
async def health() -> dict[str, Any]:
    """Liveness probe."""
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/ready")
async def ready() -> dict[str, Any]:
    """Readiness probe backed by live model-broker and MCP-gateway checks.

    ``model_router`` and ``mcp`` are advisory. ``model_router`` is not even a
    "not checked" vs "ok" binary -- a "degraded" reading means one backend is
    down, but the broker may still serve other configured models, and "unknown"
    just means the health schema wasn't parseable. ``mcp`` health-checks the
    browser-mcp mesh peer, which is an optional tool source; the harness's
    primary tool source (MCP_URL) has no HTTP health route and is gated instead
    by ``mcp_runtime.connected``. Both are excluded from the readiness gate so a
    single advisory blip does not flip this service's own readiness; they still
    show up in the response body and in ``/diagnostics`` for visibility.
    """
    dependencies = await check_dependencies(include_model_router=False)
    gating = {k: v for k, v in dependencies.items() if k not in ("model_router", "mcp")}
    if any(item["status"] != "ok" for item in gating.values()) or not mcp_runtime["connected"]:
        raise HTTPException(
            status_code=503,
            detail={"status": "degraded", "dependencies": dependencies, "mcp_runtime": mcp_runtime},
        )
    return {"status": "ready", "dependencies": dependencies, "mcp_runtime": mcp_runtime}


@app.get("/diagnostics")
async def diagnostics() -> dict[str, Any]:
    """Return a redacted operational snapshot and recent detected issues."""
    # model_router and mcp are advisory (see /ready's docstring) and excluded
    # from the same top-level status rollup for the same reason: a single
    # unhealthy model backend or optional browser peer shouldn't read as this
    # service being degraded. They remain visible per-key under "dependencies".
    gating = {k: v for k, v in dependency_state.items() if k not in ("model_router", "mcp")}
    return {
        "status": (
            "ok"
            if all(item["status"] == "ok" for item in gating.values()) and mcp_runtime["connected"]
            else "degraded"
        ),
        "service": SERVICE_NAME,
        "model": resolve_model_sync(),
        "harness_agents": HARNESS_AGENTS,
        "dependencies": dependency_state,
        "mcp_runtime": mcp_runtime,
        "active_runs": len(active_sessions),
        "recent_issues": recent_issues,
        # Latest per-model generation rates captured while platform tasks
        # polled LiteLLM (daily-activity / spend-logs). Empty until a
        # platform task has run; "source" is recent|delta|window.
        "model_throughput": _model_throughput,
        "alerting": {
            "webhook_configured": bool(ALERT_WEBHOOK_URL),
            "threshold_s": RUN_ALERT_THRESHOLD_SECONDS,
        },
        "context": {
            "compaction_threshold_tokens": context_manager.threshold_tokens,
            "tracked_sessions": len(context_manager._usage_by_session),
        },
    }


@app.get("/")
async def root() -> dict[str, Any]:
    """Agent metadata."""
    return {
        "service": "agent-framework-service",
        "agent": agent.name,
        "model": resolve_model_sync(),
        "workflows": list(WORKFLOW_CONFIGS.keys()),
        "endpoints": {
            "health": "GET /health",
            "ready": "GET /ready",
            "diagnostics": "GET /diagnostics",
            "workflows": "GET /workflows",
            "route":  'POST /route  {"message": str, "session_id": str?}',
            "chat":  'POST /chat  {"message": str, "session_id": str?, "workflow": str?}',
            "run_progress": "GET /runs/{session_id}/progress",
            "context_reset": "POST /sessions/{session_id}/context/reset",
            "tasks_submit": "POST /tasks  {\"message\": str, \"session_id\": str?}",
            "tasks_status": "GET /tasks/{task_id}",
            "tasks_by_session": "GET /tasks/session/{session_id}",
            "tasks_resume": "POST /tasks/{task_id}/resume  {\"user_input\": str?}",
            "tasks_resume_durable": "POST /tasks/session/{session_id}/resume  {\"user_input\": str?}  (after a restart)",
            "tasks_cancel": "POST /tasks/{task_id}/cancel",
            "tasks_pause": "POST /tasks/{task_id}/pause",
            "memory_purge": "POST /memory/purge  (dry_run defaults to true)",
            "memory": "See the agent-memory service on port 8003.",
        },
    }


@app.get("/runs/{session_id}/progress")
async def run_progress_status(session_id: str) -> dict[str, Any]:
    """Live progress for an in-flight (or just-finished) /chat run.

    Intended for callers that already issued the long-running POST /chat
    request and want to poll for intermediate status (current tool call,
    iteration count, elapsed time) instead of waiting in silence.
    """
    entry = run_progress.get(session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="no active run for this session")
    return {
        "session_id": session_id,
        "active": session_id in active_sessions,
        "elapsed_s": round(time.monotonic() - entry["started_at"], 1),
        "iteration": entry["iteration"],
        "last_tool": entry["last_tool"],
        "last_event": entry["last_event"],
        # Timestamped log of distinct events so far (deduped in _update_progress
        # to one entry per actual change), newest last. Lets callers render a
        # short turn-by-turn timeline instead of only the single latest line.
        "history": entry.get("history", []),
        "updated_at": entry.get("updated_at"),
        "max_iterations": MAX_RUN_ITERATIONS,
        "max_seconds": int(MAX_RUN_SECONDS),
    }


# --- Long-running task endpoints ---------------------------------------------


class TaskSubmitRequest(BaseModel):
    """Request body for submitting a long-running task."""
    message: str = Field(..., description="The task description / user request.")
    session_id: str | None = Field(
        default=None,
        description="Optional session id to continue an existing conversation.",
    )
    model: str | None = Field(
        default=None,
        description="Optional model override.",
    )
    run_id: str | None = Field(
        default=None,
        description="Client-generated trace id for cross-service correlation.",
    )
    workflow: str | None = Field(
        default=None,
        description="Optional workflow classification hint.",
    )
    subject_id: str | None = Field(default=None, max_length=128)
    chat_id: str | None = Field(default=None, max_length=128)


class TaskSubmitResponse(BaseModel):
    """Response for a submitted task (202 Accepted)."""
    task_id: str
    session_id: str
    status: str
    message: str = "Task accepted and queued for execution."


class TaskStatusResponse(BaseModel):
    """Response for polling task status."""
    task_id: str
    session_id: str
    subject_id: str
    status: str
    progress_pct: int
    current_step: int
    total_steps: int
    last_event: str
    history: list[str]
    step_status: dict[str, Any]
    verdict: str | None
    verdict_summary: str | None
    response: str
    error: str | None
    finish_reason: str | None
    created_at: str
    updated_at: str
    started_at: str | None
    finished_at: str | None
    total_duration_s: float | None
    tokens_used: int
    tokens_budget: int
    user_interventions: list[dict[str, Any]]
    project_scopes: list[str]
    working_context: dict[str, Any]
    memory_events: list[dict[str, Any]]
    project_profiles: list[dict[str, Any]]
    pending_user_input: str | None
    active: bool


class TaskResumeRequest(BaseModel):
    """Request body for resuming a paused task with user input."""
    user_input: str | None = Field(
        default=None,
        description="Optional user input to inject into the task's next step.",
    )


class MemoryPurgeRequest(BaseModel):
    subject_id: str = Field(default="", max_length=128)
    session_id: str = Field(default="", max_length=128)
    scope_type: str = Field(default="", max_length=32)
    scope_id: str = Field(default="", max_length=512)
    source_revision: str = Field(default="", max_length=128)
    older_than_days: int | None = Field(default=None, ge=1, le=3650)
    expired_only: bool = False
    superseded_only: bool = False
    dry_run: bool = True


class PlatformTaskSubmitRequest(BaseModel):
    message: str = Field(..., min_length=1, description="User request to author and execute.")
    subject_id: str = Field(..., min_length=1, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)
    run_id: str | None = Field(default=None, max_length=128)
    model: str | None = None


class PlatformTaskResponse(BaseModel):
    session_id: str
    platform_task_id: str
    correlation_id: str
    status: str
    gateway_status: str
    plan: list[dict[str, Any]]
    verdict: str | None
    verdict_summary: str | None
    response: str
    error: str | None
    # Live sub-step progress mirrored from the underlying task_runner task
    # (see PlatformTaskCoordinator._enrich_with_live_progress); defaults keep
    # this backward compatible with any persisted state from before these
    # fields existed.
    step_status: dict[str, Any] = Field(default_factory=dict)
    progress_pct: int = 0
    eta_seconds: float | None = None
    history: list[str] = Field(default_factory=list)
    # What the generator actually did while running: one entry per tool call
    # ({"step": int, "tool": str, "error": bool}). Mirrored from the
    # underlying task_runner state; empty for older persisted states.
    tool_activity: list[dict[str, Any]] = Field(default_factory=list)
    # Per-call run ledger: {seq, kind: tool|model, name, step, ms, error,
    # tokens}. The traceable per-call account (latency + tokens) that makes
    # stalls and per-call cost measurable. Mirrored from task_runner; empty for
    # older persisted states. This is what the eval/observability path reads.
    call_ledger: list[dict[str, Any]] = Field(default_factory=list)
    # The generator's live narration: the most recent streamed text fragments
    # of the running step, so the chatbot card can show "thinking out loud"
    # progress instead of a static step title. Empty for older states.
    narration: list[str] = Field(default_factory=list)
    # Model usage mirrors (already tracked on the platform state, previously
    # only internal): lets the chatbot card show token/call metrics.
    token_usage: dict[str, int] = Field(default_factory=dict)
    model_calls: int = 0
    # Model throughput from LiteLLM's daily-activity API, sampled each poll
    # while the task runs: {"tokens_per_s": float, "model": str,
    # "source": "delta"|"window"}. Works for local AND remote models
    # (supersedes the basalt-only /status probe). None when LiteLLM is
    # unreachable or has no data for the model, so consumers must treat the
    # field as optional.
    runner_status: dict[str, Any] | None = None
    # Orchestration (the plan->fan-out flow). "monolithic" = one Hatchet task for
    # the whole request (default); "orchestrated" = the planner authored a
    # multi-step plan that was written to PG/vector (plan_doc_id) and fanned out
    # into one Hatchet child task per step (child_task_ids / child_statuses).
    # Defaults keep older persisted/loaded states valid.
    mode: str = "monolithic"
    plan_doc_id: str | None = None
    child_task_ids: list[str] = Field(default_factory=list)
    child_statuses: dict[str, Any] = Field(default_factory=dict)
    # Intake-time estimate (duration_s / tokens / overrun_risk) from the
    # estimator agent, before any run launches. None when unconfigured.
    estimate: dict[str, Any] | None = None
    created_at: str
    updated_at: str


_platform_coordinators: dict[str, PlatformTaskCoordinator] = {}

# Latest per-model throughput sample captured while platform tasks poll
# LiteLLM (see PlatformTaskCoordinator._sample_runner_status). Keyed by
# model; value is the most recent {"tokens_per_s", "model", "source",
# "sampled_at"} dict. Surfaced on /diagnostics so the health screen shows
# real generation rates without re-querying LiteLLM on every probe.
_model_throughput: dict[str, dict[str, Any]] = {}


def _record_model_throughput(model: str, sample: dict[str, Any]) -> None:
    """Cache the latest throughput sample for a model (best-effort)."""
    if not model:
        return
    _model_throughput[model] = {
        **sample,
        "sampled_at": datetime.now(timezone.utc).isoformat(),
    }


def _platform_enabled() -> bool:
    return os.environ.get("TASK_GATEWAY_ENABLED", "false").lower() == "true"


def _platform_coordinator(model: str | None = None) -> PlatformTaskCoordinator:
    if not _platform_enabled():
        raise HTTPException(status_code=503, detail={"error": "task_gateway_disabled"})
    token = load_gateway_token()
    if not token:
        raise HTTPException(status_code=503, detail={"error": "task_gateway_token_missing"})
    model_key = model or ""
    if model_key not in _platform_coordinators:
        selected_model = model or resolve_model_sync()
        agents = build_pipeline_agents(
            mcp_tool,
            model=selected_model,
            extra_tools=EXTRA_MCP_TOOLS,
            context_window_tokens=model_context_window(selected_model),
        )
        _platform_coordinators[model_key] = PlatformTaskCoordinator(
            gateway=TaskGatewayClient(
                os.environ.get("TASK_GATEWAY_URL", "http://127.0.0.1:8020"),
                token,
            ),
            session_store=session_store,
            planner_agent=agents["planner"],
            evaluator_agent=agents["evaluator"],
            triage_agent=agents.get("triage"),
            estimator_agent=agents.get("estimator"),
            trace_fn=trace_event,
            task_state_lookup=_load_task_state_async,
            default_step_seconds=TASK_MAX_STEP_SECONDS,
            activity_client=LiteLLMActivityClient(
                os.environ.get("LITELLM_BASE_URL", BASE_URL),
                # Dedicated read-only-admin telemetry key (least privilege,
                # survives master-key rotation); falls back to the master key
                # only if the dedicated key is not configured.
                os.environ.get("LITELLM_TELEMETRY_KEY")
                or os.environ.get("LITELLM_MASTER_KEY", API_KEY),
            ),
            throughput_observer=_record_model_throughput,
            plan_store_fn=_store_platform_plan,
            orchestrate_fn=_should_orchestrate,
        )
    return _platform_coordinators[model_key]


def _platform_response(state: PlatformTaskState) -> PlatformTaskResponse:
    return PlatformTaskResponse(**state.to_dict())


@app.post("/platform/tasks", status_code=202, response_model=PlatformTaskResponse)
async def submit_platform_task(
    req: PlatformTaskSubmitRequest,
    request: Request,
) -> PlatformTaskResponse:
    session_id = req.session_id or f"platform-{uuid.uuid4().hex[:12]}"
    correlation_id = req.run_id or uuid.uuid4().hex
    selected_model = req.model or await resolve_model()
    coordinator = _platform_coordinator(selected_model)
    try:
        with start_span(
            "agent.platform.submit",
            attributes={
                "chat.id": session_id,
                "enduser.id": req.subject_id,
                "gen_ai.request.model": selected_model,
                "run.id": correlation_id,
                "workflow": "agent_v1",
            },
            context=extracted_context(dict(request.headers)),
        ):
            # Return 202 immediately and run the intake pipeline (triage -> plan
            # -> estimate -> launch) in the background; the client's poll loop
            # discovers the routed state (mode/estimate/children) once intake
            # completes. Blocking the POST on the multi-model intake timed out
            # clients on slow/local models (60-90s observed).
            state = await coordinator.submit_async(
                message=req.message.strip(),
                subject_id=req.subject_id,
                session_id=session_id,
                correlation_id=correlation_id,
                model=selected_model,
            )
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "session_store_unavailable", "message": str(exc)},
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "task_gateway_unavailable", "message": str(exc)[:300]},
        ) from exc
    return _platform_response(state)


@app.get("/platform/tasks/{session_id}", response_model=PlatformTaskResponse)
async def poll_platform_task(session_id: str, subject_id: str) -> PlatformTaskResponse:
    try:
        existing_session = await session_store.get(session_id)
        if existing_session is None:
            raise HTTPException(status_code=404, detail="Platform task not found.")
        data = existing_session.state.get("_platform_task")
        if not isinstance(data, dict) or data.get("subject_id") != subject_id:
            raise HTTPException(status_code=404, detail="Platform task not found.")
        coordinator = _platform_coordinator(data.get("model") or None)
        state = await coordinator.poll(session_id)
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "session_store_unavailable", "message": str(exc)},
        ) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Platform task not found.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "task_gateway_unavailable", "message": str(exc)[:300]},
        ) from exc
    return _platform_response(state)


@app.post("/platform/tasks/{session_id}/cancel", response_model=PlatformTaskResponse)
async def cancel_platform_task(session_id: str, subject_id: str) -> PlatformTaskResponse:
    """Abort a running platform task (the user-facing "stop" control).

    Cancels the gateway task, which cancels the underlying task_runner task
    at its next step boundary, and projects the state to "cancelled" so
    clients see the terminal state immediately. A failed step now also stops
    the run fail-fast (task_runner.fail_fast), so an aborted run after a
    failure does not keep burning time on doomed steps.
    """
    try:
        existing_session = await session_store.get(session_id)
        if existing_session is None:
            raise HTTPException(status_code=404, detail="Platform task not found.")
        data = existing_session.state.get("_platform_task")
        if not isinstance(data, dict) or data.get("subject_id") != subject_id:
            raise HTTPException(status_code=404, detail="Platform task not found.")
        coordinator = _platform_coordinator(data.get("model") or None)
        state = await coordinator.cancel(session_id)
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "session_store_unavailable", "message": str(exc)},
        ) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Platform task not found.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "task_gateway_unavailable", "message": str(exc)[:300]},
        ) from exc
    return _platform_response(state)


def _mcp_text_items(raw: Any) -> list[str]:
    """Return each text payload from an MCP tool result separately.

    An MCP result carries the tool's text output AND a structuredContent
    mirror of it ({"result": "<same json>"}). Joining those with newlines
    produces two concatenated JSON documents, which json.loads rejects with
    "Extra data" -- so treat each content item as its own candidate payload.
    """
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    texts: list[str] = []
    for item in items:
        if isinstance(item, dict):
            text = item.get("text")
        else:
            text = getattr(item, "text", None)
        if text is None and not isinstance(item, (dict, list, tuple)):
            text = str(item)
        if isinstance(text, str) and text.strip():
            texts.append(text)
    return texts


def _mcp_json_list(raw: Any) -> list[Any]:
    """Decode the first MCP text payload that yields a JSON list.

    Also unwraps the structuredContent form {"result": "<json string>"},
    so either content item can satisfy the parse.
    """
    errors: list[str] = []
    for text in _mcp_text_items(raw):
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError as exc:
            errors.append(str(exc))
            continue
        if isinstance(decoded, dict) and "result" in decoded:
            inner = decoded["result"]
            if isinstance(inner, str):
                try:
                    inner = json.loads(inner)
                except json.JSONDecodeError as exc:
                    errors.append(str(exc))
                    continue
            decoded = inner
        if isinstance(decoded, list):
            return decoded
    raise ValueError(
        "MCP result contained no JSON directory list"
        + (f" ({errors[0]})" if errors else "")
    )


async def _project_preflight(task: TaskState) -> str | None:
    message = task.pending_user_input or task.message
    if not (task.project_profiles or task.unresolved_projects or "/opt/dev-projects" in message or "project root:" in message.lower()
            or re.search(r"(?<![\w/])@[A-Za-z]", message)):
        return None
    try:
        selected_profiles = resolve_project_profiles(message)
        override = explicit_project_root(message)
        needs_inventory = not override and (not selected_profiles or any(profile.root.startswith("/opt/dev-projects/") for profile in selected_profiles))
        inventory = []
        if needs_inventory:
            async with asyncio.timeout(15):
                raw = await mcp_tool.call_tool("list_directory", path="/opt/dev-projects")
            inventory = _mcp_json_list(raw)
        names = [item["name"] for item in inventory
                 if isinstance(item, dict) and item.get("type") == "directory"
                 and isinstance(item.get("name"), str) and not item.get("is_symlink")]
        verified_roots = []
        for profile in selected_profiles:
            if override or not profile.root.startswith("/opt/dev-projects/"):
                async with asyncio.timeout(15):
                    root_result = await mcp_tool.call_tool("list_directory", path=profile.root)
                _mcp_json_list(root_result)
                verified_roots.append(profile.root)
        resolution = resolve_verified_projects(message, names, tuple(verified_roots))
        if not resolution.profiles and not resolution.unresolved and task.project_profiles:
            resolution = resolve_verified_projects(
                " ".join(str(profile["root"]) for profile in task.project_profiles), names, tuple(verified_roots)
            )
        task.unresolved_projects = [{"token": item.token, "suggestions": list(item.suggestions)}
                                    for item in resolution.unresolved]
        if resolution.unresolved or not resolution.profiles:
            candidates = sorted({name for item in resolution.unresolved for name in item.suggestions}) or sorted(names)
            return ("Confirm the project before work starts. Directories under /opt/dev-projects: "
                    + ", ".join(candidates) + ". Resume with the exact @project tag or full project path.")
        task.project_profiles = [profile.to_dict() for profile in resolution.profiles]
        task.project_scopes = [profile.root for profile in resolution.profiles]
        task.working_context["verified_project_roots"] = task.project_scopes
        task.add_event("Project roots verified: " + ", ".join(task.project_scopes))
        return None
    except Exception as exc:
        return (
            f"Project discovery failed ({type(exc).__name__}: {str(exc)[:200]}). "
            "No project work started. Resume with the exact project path, or check "
            "Ubuntu MCP access if this repeats."
        )


def _rebuild_runner(task_state: TaskState) -> TaskRunner:
    """Rebuild a TaskRunner for a durable, no-longer-in-memory task.

    Used by the resume endpoint after a restart, when the persisted
    ``TaskState`` survived but its ``asyncio.Task`` did not. The runner's
    ``run()`` detects the existing plan and continues from the first step
    without a recorded result, so the work picks up where it left off.
    """
    task_model = task_state.model or resolve_model_sync()
    task_context_window = min(
        TASK_CONTEXT_WINDOW_TOKENS, model_context_window(task_model)
    )
    pipeline_agents = build_pipeline_agents(
        mcp_tool,
        model=task_model,
        extra_tools=EXTRA_MCP_TOOLS,
        context_window_tokens=task_context_window,
    )
    return TaskRunner(
        task_state,
        planner_agent=pipeline_agents["planner"],
        generator_agent=pipeline_agents["generator"],
        evaluator_agent=pipeline_agents["evaluator"],
        session_store=session_store,
        trace_event_fn=trace_event,
        update_progress_fn=_update_progress,
        max_step_seconds=TASK_MAX_STEP_SECONDS,
        max_total_seconds=TASK_MAX_TOTAL_SECONDS,
        context_window_tokens=task_context_window,
        max_output_tokens=TASK_MAX_OUTPUT_TOKENS,
        memory_query_fn=_query_task_memory,
        memory_store_fn=_store_task_completion_memory,
        project_preflight_fn=_project_preflight,
    )


async def _load_task_state_async(session_id: str, task_id: str = "") -> TaskState | None:
    """Load task state from the durable session store.

    If ``task_id`` is empty, returns the task for the session regardless of
    task_id (used by the session-based lookup endpoint).
    """
    try:
        session = await session_store.get(session_id)
    except SessionStoreError:
        return None
    if session is None:
        return None
    task_data = session.state.get(TASK_STATE_KEY)
    if task_data is None:
        return None
    task_state = TaskState.from_dict(task_data)
    if task_id and task_state.task_id != task_id:
        return None
    return task_state


async def sweep_orphaned_tasks(limit: int = 200) -> int:
    """Mark persisted tasks that lost their in-memory runner as interrupted.

    The durable ``TaskState`` survives a restart, but the live ``TaskRunner``
    lives only in this process. Without a sweep, a task left in an active
    status by a crash or deploy looks in-progress forever: ``/tasks`` reports it
    active, and ``POST /tasks`` for the same session refuses to start a new run.
    This runs once at startup, when the registry is necessarily empty, so every
    persisted task still in an active status is an orphan. We surface orphans as
    ``paused`` (finish_reason ``interrupted``) rather than cancelling them, so a
    caller can review progress at step N and resume via ``POST /tasks/{id}/resume``
    -- which rebuilds the runner from the durable plan and continues where it
    left off. Returns the number swept.
    """
    active = (PENDING, PLANNING, RUNNING, PAUSED)
    swept = 0
    try:
        sessions = await session_store.list_sessions(limit=limit)
    except SessionStoreError as exc:
        logger.warning("orphaned-task sweep skipped: session store unavailable: %s", exc)
        return 0
    for entry in sessions:
        session_id = entry.get("session_id")
        if not session_id:
            continue
        try:
            session = await session_store.get(session_id)
        except SessionStoreError:
            continue
        if session is None:
            continue
        data = session.state.get(TASK_STATE_KEY)
        if not isinstance(data, dict) or data.get("status") not in active:
            continue
        if task_registry.is_active(data.get("task_id", "")):
            continue  # a live runner exists in this process, not an orphan
        step_no = data.get("current_step") or 0
        review_note = (
            f"Service was interrupted (restart/deploy) at step {step_no}; "
            "review progress and resume to continue."
        )
        data["status"] = PAUSED
        data["finish_reason"] = "interrupted"
        data["error"] = (data.get("error") or "") or "Task interrupted by a service restart."
        data["pending_user_input"] = review_note
        interventions = data.get("user_interventions")
        if isinstance(interventions, list):
            interventions.append(
                {
                    "step": step_no,
                    "input": review_note,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            )
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
        session.state[TASK_STATE_KEY] = data
        try:
            await session_store.set(session_id, session)
            swept += 1
            trace_event(
                data.get("run_id", ""), session_id, "task_orphaned_on_restart",
                task_id=data.get("task_id"),
            )
        except SessionStoreError as exc:
            logger.warning(
                "failed to sweep orphaned task",
                extra={"fields": {"session_id": session_id, "error": str(exc)[:200]}},
            )
    if swept:
        logger.warning("swept orphaned tasks on startup", extra={"fields": {"count": swept}})
    return swept


@app.post("/tasks", status_code=202, response_model=TaskSubmitResponse)
async def submit_task(
    req: TaskSubmitRequest,
    authorization: Annotated[str | None, Header()] = None,
    x_subject_id: Annotated[str | None, Header()] = None,
) -> TaskSubmitResponse:
    """Submit a long-running task. Returns 202 immediately with a task_id.

    The task executes in the background: planner → generator (step-by-step)
    → evaluator. Poll GET /tasks/{task_id} for status and results.
    """
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="message must not be empty")
    if req.workflow == "agent_v1":
        expected = f"Bearer {load_gateway_token()}"
        if (
            authorization is None
            or x_subject_id is None
            or req.subject_id != x_subject_id
            or not compare_digest(authorization, expected)
        ):
            raise HTTPException(status_code=401, detail="invalid agent_v1 identity")

    session_id = req.session_id or f"task-{uuid.uuid4().hex[:12]}"
    task_id = uuid.uuid4().hex
    run_id = req.run_id or uuid.uuid4().hex

    # Re-adopt the same durable run even after it reaches a terminal state. This
    # prevents a supervising workflow retry from repeating external side effects.
    existing = await _load_task_state_async(session_id)
    if existing and req.run_id and existing.run_id == req.run_id:
        return TaskSubmitResponse(
            task_id=existing.task_id,
            session_id=session_id,
            status=existing.status,
            message="Existing idempotent task returned for this run.",
        )
    if existing and existing.status in (PENDING, PLANNING, RUNNING, PAUSED):
        # Return the existing task instead of creating a duplicate
        return TaskSubmitResponse(
            task_id=existing.task_id,
            session_id=session_id,
            status=existing.status,
            message="Task already in progress for this session.",
        )

    task_model = req.model or await resolve_model()
    task_context_window = min(
        TASK_CONTEXT_WINDOW_TOKENS, model_context_window(task_model)
    )

    # Create the task state
    resolution = resolve_project_resolution(req.message)
    resolved_profiles = resolution.profiles
    project_scopes = _project_scopes(req.message)
    for profile in resolved_profiles:
        if profile.root not in project_scopes:
            project_scopes.append(profile.root)
    task_state = TaskState(
        task_id=task_id,
        session_id=session_id,
        run_id=run_id,
        message=req.message,
        status=PENDING,
        model=task_model,
        subject_id=req.subject_id or "",
        chat_id=req.chat_id or session_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        updated_at=datetime.now(timezone.utc).isoformat(),
        tokens_budget=task_context_window,
        project_scopes=project_scopes,
        project_profiles=[profile.to_dict() for profile in resolved_profiles],
        unresolved_projects=[
            {"token": item.token, "suggestions": list(item.suggestions)}
            for item in resolution.unresolved
        ],
    )

    try:
        session = await session_store.get(session_id)
        if session is None:
            session = AgentSession(session_id=session_id)
        session.state[TASK_STATE_KEY] = task_state.to_dict()
        await session_store.set(session_id, session)
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "session_store_unavailable", "message": str(exc)},
        ) from exc

    pipeline_agents = build_pipeline_agents(
        mcp_tool,
        model=task_model,
        extra_tools=EXTRA_MCP_TOOLS,
        context_window_tokens=task_context_window,
    )
    runner = TaskRunner(
        task_state,
        planner_agent=pipeline_agents["planner"],
        generator_agent=pipeline_agents["generator"],
        evaluator_agent=pipeline_agents["evaluator"],
        session_store=session_store,
        trace_event_fn=trace_event,
        update_progress_fn=_update_progress,
        max_step_seconds=TASK_MAX_STEP_SECONDS,
        max_total_seconds=TASK_MAX_TOTAL_SECONDS,
        context_window_tokens=task_context_window,
        max_output_tokens=TASK_MAX_OUTPUT_TOKENS,
        memory_query_fn=_query_task_memory,
        memory_store_fn=_store_task_completion_memory,
        project_preflight_fn=_project_preflight,
    )
    await task_registry.start(task_id, runner)

    trace_event(run_id, session_id, "task_submitted", task_id=task_id, message=req.message[:200])
    logger.info(
        "task submitted",
        extra={"fields": {
            "task_id": task_id,
            "session_id": session_id,
            "run_id": run_id,
            "message_preview": req.message[:120],
        }},
    )

    return TaskSubmitResponse(
        task_id=task_id,
        session_id=session_id,
        status=PENDING,
    )


@app.post("/memory/purge")
async def purge_memory(req: MemoryPurgeRequest) -> dict[str, Any]:
    """Preview or delete stale scoped memories; dry-run is the safe default."""
    try:
        result = await memory_client.purge(**req.model_dump())
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "memory_purge_unavailable", "message": str(exc)},
        ) from exc
    logger.info(
        "memory.purge_requested",
        extra={"fields": {
            **req.model_dump(),
            "matched_count": result.get("matched_count"),
            "deleted_count": result.get("deleted_count"),
        }},
    )
    return result


@app.get("/tasks/{task_id}", response_model=TaskStatusResponse)
async def get_task_status(task_id: str) -> TaskStatusResponse:
    """Poll the status of a long-running task.

    Returns the task's current state: status, progress, step results,
    verdict, and final response (when complete).
    """
    # We need to find the session_id for this task_id. The task_id is stored
    # in the session state, so we need a way to look it up. For now, the
    # client must pass the session_id as a query parameter, or we scan.
    # A production system would use a task index; for now we use the
    # in-memory registry for active tasks and the session store for durable ones.

    # Check in-memory registry first (active tasks)
    runner = task_registry.get(task_id)
    if runner:
        task_state = runner.task
        active = True
    else:
        # Try to find the task in the session store. The client should pass
        # the session_id as a query parameter for durable lookups.
        # For now, return 404 if not in memory.
        raise HTTPException(
            status_code=404,
            detail="Task not found. If the task is durable, pass session_id as a query parameter.",
        )

    return TaskStatusResponse(
        task_id=task_state.task_id,
        session_id=task_state.session_id,
        subject_id=task_state.subject_id,
        status=task_state.status,
        progress_pct=task_state.progress_pct,
        current_step=task_state.current_step,
        total_steps=task_state.total_steps,
        last_event=task_state.last_event,
        history=task_state.history,
        step_status=task_state.step_status(),
        verdict=task_state.verdict,
        verdict_summary=task_state.verdict_summary,
        response=task_state.response,
        error=task_state.error,
        finish_reason=task_state.finish_reason,
        created_at=task_state.created_at,
        updated_at=task_state.updated_at,
        started_at=task_state.started_at,
        finished_at=task_state.finished_at,
        total_duration_s=task_state.total_duration_s,
        tokens_used=task_state.tokens_used,
        tokens_budget=task_state.tokens_budget,
        user_interventions=task_state.user_interventions,
        project_scopes=task_state.project_scopes,
        working_context=task_state.working_context,
        memory_events=task_state.memory_events,
        project_profiles=task_state.project_profiles,
        pending_user_input=task_state.pending_user_input,
        active=active,
    )


@app.get("/tasks/session/{session_id}")
async def get_task_by_session(session_id: str) -> dict[str, Any]:
    """Get the task state for a session (durable lookup).

    This is the primary polling endpoint for clients that know the session_id
    but not the task_id. Returns the full task state from the session store.
    """
    task_state = await _load_task_state_async(session_id, "")
    if task_state is None:
        raise HTTPException(status_code=404, detail="No task found for this session")

    active = task_registry.is_active(task_state.task_id)
    return {
        "task_id": task_state.task_id,
        "session_id": task_state.session_id,
        "subject_id": task_state.subject_id,
        "chat_id": task_state.chat_id,
        "status": task_state.status,
        "progress_pct": task_state.progress_pct,
        "current_step": task_state.current_step,
        "total_steps": task_state.total_steps,
        "last_event": task_state.last_event,
        "history": task_state.history,
        "tool_activity": task_state.tool_activity[-60:],
        "narration": task_state.narration[-40:],
        "step_status": task_state.step_status(),
        "verdict": task_state.verdict,
        "verdict_summary": task_state.verdict_summary,
        "response": task_state.response,
        "error": task_state.error,
        "finish_reason": task_state.finish_reason,
        "created_at": task_state.created_at,
        "updated_at": task_state.updated_at,
        "started_at": task_state.started_at,
        "finished_at": task_state.finished_at,
        "total_duration_s": task_state.total_duration_s,
        "tokens_used": task_state.tokens_used,
        "tokens_budget": task_state.tokens_budget,
        "user_interventions": task_state.user_interventions,
        "pending_user_input": task_state.pending_user_input,
        "active": active,
    }


async def _resume_durable(session_id: str, user_input: str | None) -> dict[str, Any]:
    """Reload a session's persisted task and continue it in the background.

    Returns a status dict, or raises HTTPException when the task is missing,
    still has a live runner (caller should use the task-id resume), or is not in
    a resumable (paused-with-plan) state.
    """
    task_state = await _load_task_state_async(session_id)
    if task_state is None:
        raise HTTPException(status_code=404, detail="No task found for this session")
    if task_registry.is_active(task_state.task_id):
        raise HTTPException(
            status_code=409,
            detail="Task is already active in this process. Use POST /tasks/{task_id}/resume.",
        )
    if task_state.status != PAUSED or not task_state.plan:
        raise HTTPException(
            status_code=409,
            detail=f"Task is in status '{task_state.status}' and is not resumable.",
        )
    runner = _rebuild_runner(task_state)
    runner.resume(user_input)  # sets status RUNNING + injects input
    await task_registry.start(task_state.task_id, runner)
    trace_event(
        task_state.run_id, session_id, "task_resumed_durable",
        task_id=task_state.task_id, from_step=len(task_state.step_results) + 1,
        user_input=user_input[:200] if user_input else None,
    )
    return {
        "task_id": task_state.task_id,
        "session_id": session_id,
        "status": RUNNING,
        "message": (
            "Durable task resumed; continuing from the first incomplete step."
            + (" User input will be injected at the next step." if user_input else "")
        ),
    }


@app.post("/tasks/session/{session_id}/resume")
async def resume_task_by_session(
    session_id: str, req: TaskResumeRequest
) -> dict[str, Any]:
    """Resume a durable (post-restart) paused task by its session id.

    This is the resume path after a service restart: the in-memory runner is
    gone, but the persisted plan is reloaded and a fresh runner continues at the
    first step that has no recorded result.
    """
    return await _resume_durable(session_id, req.user_input)


@app.post("/platform/tasks/{session_id}/resume")
async def resume_chat_task(session_id: str, subject_id: str, req: TaskResumeRequest) -> dict[str, Any]:
    if not req.user_input or not req.user_input.strip() or len(req.user_input) > 4000:
        raise HTTPException(status_code=400, detail="Provide a correction of 1 to 4000 characters.")
    session = await session_store.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    platform = session.state.get("_platform_task")
    if isinstance(platform, dict):
        if platform.get("subject_id") != subject_id:
            raise HTTPException(status_code=404, detail="Task not found.")
        inner_id = agent_task_session_id(session_id, platform["correlation_id"])
    else:
        inner_id = session_id
    state = await _load_task_state_async(inner_id)
    if state is None or state.chat_id != session_id or state.subject_id != subject_id:
        raise HTTPException(status_code=404, detail="Task not found.")
    runner = task_registry.get(state.task_id)
    if runner is None or runner.task.status != PAUSED:
        raise HTTPException(status_code=409, detail="Task is not paused in this process. Inspect its durable state before recovery.")
    runner.resume(req.user_input.strip())
    await runner._checkpoint()
    return {"task_id": state.task_id, "status": RUNNING, "message": "Correction received; resuming the unfinished work."}


@app.post("/tasks/{task_id}/resume")
async def resume_task(task_id: str, req: TaskResumeRequest) -> dict[str, Any]:
    """Resume a paused task that has a live runner in this process.

    For a task whose runner is gone (the service restarted), resume via
    ``POST /tasks/session/{session_id}/resume`` instead -- that endpoint can
    reload the durable plan because it knows the ``session_id``.
    """
    runner = task_registry.get(task_id)
    if runner is None:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "task_not_active",
                "message": (
                    "Task has no live runner (service restarted or task finished). "
                    "Resume via POST /tasks/session/{session_id}/resume so the "
                    "durable plan can be reloaded and continued."
                ),
            },
        )

    if runner.task.status not in (PAUSED, RUNNING):
        raise HTTPException(
            status_code=409,
            detail=f"Task is in status '{runner.task.status}', cannot resume.",
        )

    runner.resume(req.user_input)
    trace_event(
        runner.task.run_id, runner.task.session_id, "task_resumed",
        task_id=task_id, user_input=req.user_input[:200] if req.user_input else None,
    )
    return {
        "task_id": task_id,
        "status": runner.task.status,
        "message": "Task resumed." + (" User input will be injected at the next step." if req.user_input else ""),
    }


@app.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> dict[str, Any]:
    """Cancel a running task. The task will stop after the current step completes."""
    runner = task_registry.get(task_id)
    if runner is None:
        raise HTTPException(
            status_code=404,
            detail="Task not found in memory.",
        )

    runner.cancel()
    trace_event(
        runner.task.run_id, runner.task.session_id, "task_cancel_requested",
        task_id=task_id,
    )
    return {
        "task_id": task_id,
        "status": "cancelling",
        "message": "Cancel requested. The task will stop after the current step completes.",
    }


@app.post("/tasks/{task_id}/pause")
async def pause_task(task_id: str) -> dict[str, Any]:
    """Pause a running task. It will stop after the current step completes."""
    runner = task_registry.get(task_id)
    if runner is None:
        raise HTTPException(
            status_code=404,
            detail="Task not found in memory.",
        )

    runner.pause()
    trace_event(
        runner.task.run_id, runner.task.session_id, "task_paused",
        task_id=task_id,
    )
    return {
        "task_id": task_id,
        "status": PAUSED,
        "message": "Task paused. Use POST /tasks/{task_id}/resume to continue.",
    }


# --- Workflow discovery and routing -----------------------------------------


@app.get("/workflows")
async def list_workflows() -> dict[str, Any]:
    """Return the list of available workflows with their descriptions.

    Used by clients and diagnostics to discover what the service can do.
    """
    return {
        "workflows": [
            {
                "name": name,
                "description": config["description"],
                "pipeline": ["planner", "generator", "evaluator"],
            }
            for name, config in WORKFLOW_CONFIGS.items()
        ],
        "default": DEFAULT_WORKFLOW,
    }


@app.get("/project-profiles")
async def list_project_profiles() -> dict[str, Any]:
    """Return the deterministic project taxonomy used by durable tasks."""
    return {
        "profiles": [
            {**profile.to_dict(), "tag": f"@{profile.project_id}"}
            for profile in PROJECT_PROFILES
        ],
        "count": len(PROJECT_PROFILES),
        "usage": (
            "Use @project-id, a configured alias, or the canonical /opt path "
            "in a durable request. Example: /durable Audit @audiobrain documentation."
        ),
    }


@app.post("/sessions/{session_id}/context/reset")
async def reset_session_context(session_id: str) -> dict[str, Any]:
    """Clear active model context while retaining the archived session log."""
    if session_id in active_sessions:
        raise HTTPException(status_code=409, detail="Cannot reset context during an active run.")
    try:
        await session_store.validate_session_id(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        session = await session_store.get(session_id)
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "session_store_unavailable", "message": str(exc)},
        ) from exc
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
    messages_archived = context_manager.reset_context(session, session_id)
    try:
        await session_store.set(session_id, session)
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "session_store_unavailable", "message": str(exc)},
        ) from exc
    return {
        "session_id": session_id,
        "messages_archived": messages_archived,
        "context_tokens": 0,
    }


def _classify_workflow(message: str) -> str:
    """Heuristic classification of a user message into a workflow.

    Uses keyword matching as a lightweight, zero-latency classifier.
    This is intentionally simple — the goal is to route the request to the
    right specialist, not to understand it. A more sophisticated classifier
    can be used in the future.
    """
    msg = message.lower()

    # Planning signals
    planning_keywords = ["plan", "design", "architecture", "roadmap", "strategy", "approach", "how should i", "what should i build", "break down", "outline"]
    if any(kw in msg for kw in planning_keywords):
        return "planning"

    # Coding signals
    coding_keywords = ["implement", "code", "fix", "bug", "error", "patch", "refactor", "add", "create", "write", "build", "develop", "function", "class", "method", "endpoint", "api", "test", "lint", "compile", "deploy", "migrate", "update", "change", "modify", "edit", "delete", "remove", "rename", "move", "copy"]
    if any(kw in msg for kw in coding_keywords):
        return "coding"

    # Research signals
    research_keywords = ["research", "investigate", "analyze", "analyse", "compare", "evaluate", "benchmark", "why", "how does", "how do", "explain", "understand", "find", "search", "look into", "dig into", "explore", "survey", "review the literature"]
    if any(kw in msg for kw in research_keywords):
        return "research"

    # Review signals
    review_keywords = ["review", "audit", "check", "assess", "quality", "security", "vulnerability", "code review", "pull request", "pr ", "diff", "changes look", "is this correct", "does this work"]
    if any(kw in msg for kw in review_keywords):
        return "review"

    # Default: concierge for everything else
    return DEFAULT_WORKFLOW


@app.post("/route", response_model=RouteResponse)
async def route(req: RouteRequest) -> RouteResponse:
    """Classify the request and run the shared three-stage pipeline.

    The classification is a hint for the planner; stage agents are shared.
    """
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="message must not be empty")

    workflow = _classify_workflow(req.message)
    logger.info(
        "route classified",
        extra={"fields": {"workflow": workflow, "message_preview": req.message[:120]}},
    )

    # Build a ChatRequest with the classified workflow and delegate to run_chat.
    chat_req = ChatRequest(
        message=req.message,
        model=req.model,
        session_id=req.session_id,
        workflow=workflow,
    )
    session_id = req.session_id or f"anon-{os.urandom(8).hex()}"
    if session_id in active_sessions:
        logger.warning("agent run already active", extra={"fields": {"session_id": session_id}})
        raise HTTPException(
            status_code=409,
            detail="This conversation already has an active harness run. No new run was started. Wait for its result; do not retry or submit overlapping work.",
        )
    active_sessions.add(session_id)
    try:
        result = await run_chat(chat_req, session_id)
        return RouteResponse(
            response=result.response,
            session_id=result.session_id,
            model=result.model,
            workflow=workflow,
            status=result.status,
            pending_tasks=result.pending_tasks,
            finish_reason=result.finish_reason,
        )
    finally:
        active_sessions.remove(session_id)


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, request: Request) -> ChatResponse:
    """Allow only one active run per durable conversation."""
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="message must not be empty")

    session_id = req.session_id or f"anon-{os.urandom(8).hex()}"
    if session_id in active_sessions:
        logger.warning("agent run already active", extra={"fields": {"session_id": session_id}})
        raise HTTPException(
            status_code=409,
            detail="This conversation already has an active harness run. No new run was started. Wait for its result; do not retry or submit overlapping work.",
        )
    active_sessions.add(session_id)
    try:
        parent_context = extracted_context(dict(request.headers))
        with start_span(
            "agent.run",
            attributes={
                "chat.id": session_id,
                "gen_ai.request.model": req.model or "default",
                "run.id": req.run_id or "",
                "workflow": req.workflow or "default",
            },
            context=parent_context,
        ):
            return await run_chat(req, session_id)
    finally:
        active_sessions.remove(session_id)


async def run_chat(req: ChatRequest, session_id: str) -> ChatResponse:
    """Run the three-stage pipeline on a message, continuing its session."""
    request_model = req.model or os.environ.get("GENERATOR_MODEL") or await resolve_model()
    request_context_window = model_context_window(request_model)

    # Load an existing session (working copy) or start a fresh one.
    try:
        session: AgentSession | None = await session_store.get(session_id)
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "session_store_unavailable", "message": str(exc)},
        ) from exc

    run_id = req.run_id or uuid.uuid4().hex
    request_id = run_id
    queue_start = time.monotonic()
    logger.info(
        "agent run started",
        extra={"fields": {"request_id": request_id, "session_id": session_id, "model": request_model, "run_id": run_id, "workflow": req.workflow}},
    )
    trace_event(run_id, session_id, "run_start", model=request_model, workflow=req.workflow)

    try:
        memories = await memory_client.query(session_id, req.message)
    except RuntimeError as exc:
        trace_event(
            run_id, session_id, "memory_query_error", error=str(exc)[:200]
        )
        raise HTTPException(
            status_code=503,
            detail={"error": "memory_service_unavailable", "message": str(exc)},
        ) from exc
    memory_context = "\n".join(
        f"- {item['content']}" for item in memories if isinstance(item, dict) and item.get("content")
    )
    workflow_hint = WORKFLOW_CONFIGS.get(req.workflow or "", {}).get("description")
    pipeline_agents = build_pipeline_agents(
        mcp_tool,
        model=request_model,
        extra_tools=EXTRA_MCP_TOOLS,
        context_window_tokens=request_context_window,
    )

    if session is None:
        session = pipeline_agents["generator"].create_session(session_id=session_id)

    pipeline_result: PipelineResult | None = None
    model_call_start = time.monotonic()
    try:
        async with context_manager.bind(
            session_id,
            run_id,
            context_window_tokens=request_context_window,
            max_output_tokens=HARNESS_MAX_OUTPUT_TOKENS,
        ):
            async with asyncio.timeout(MAX_RUN_SECONDS):
                pipeline_result = await run_pipeline(
                    req.message,
                    session,
                    planner_agent=pipeline_agents["planner"],
                    generator_agent=pipeline_agents["generator"],
                    evaluator_agent=pipeline_agents["evaluator"],
                    session_id=session_id,
                    run_id=run_id,
                    trace_event_fn=trace_event,
                    update_progress_fn=_update_progress,
                    max_run_seconds=MAX_RUN_SECONDS,
                    memory_context=memory_context,
                    workflow_hint=workflow_hint,
                    context_window_tokens=request_context_window,
                )
    except TimeoutError:
        logger.warning(
            "pipeline run timed out",
            extra={"fields": {"request_id": request_id, "session_id": session_id, "model": request_model}},
        )
        trace_event(run_id, session_id, "run_timeout", model=request_model, elapsed_s=round(time.monotonic() - model_call_start, 1))
        pipeline_result = PipelineResult(
            status="incomplete",
            finish_reason="timeout",
            error=f"Pipeline timed out after {MAX_RUN_SECONDS}s",
        )
    except Exception as exc:  # noqa: BLE001 - surface upstream errors as 502
        classified = _classify_upstream_error(exc)
        raw_text = str(exc)
        logger.exception(
            "pipeline run failed",
            extra={
                "fields": {
                    "request_id": request_id,
                    "session_id": session_id,
                    "model": request_model,
                    "duration_ms": round((time.monotonic() - queue_start) * 1000, 1),
                    "failure_component": classified["component"],
                }
            },
        )
        _record_issue(classified["component"], f"request {request_id}: {classified['message']}")
        trace_event(run_id, session_id, "run_error", model=request_model, component=classified["component"], message=classified["message"][:200])
        raise HTTPException(
            status_code=502,
            detail={
                "error": "agent_run_failed",
                "component": classified["component"],
                "message": classified["message"],
                "raw": raw_text[:500],
            },
        ) from exc
    finally:
        run_progress.pop(session_id, None)
        conversation = session.state.setdefault("in_memory", {}).setdefault("messages", [])
        conversation.append({"role": "user", "content": req.message})
        if pipeline_result and pipeline_result.response:
            conversation.append(
                {"role": "assistant", "content": pipeline_result.response}
            )
        context_manager.prepare_session(
            session_id,
            session,
            context_window_tokens=request_context_window,
        )
        try:
            await session_store.set(session_id, session)
        except SessionStoreError as exc:
            raise HTTPException(
                status_code=503,
                detail={"error": "session_store_unavailable", "message": str(exc)},
            ) from exc

    # Map PipelineResult → ChatResponse fields
    if pipeline_result and pipeline_result.status == "failed":
        outcome = {
            "response": f"Pipeline failed: {pipeline_result.error or 'unknown stage failure'}. "
            "Host changes may already have been applied; inspect the session before retrying.",
            "status": "incomplete",
            "pending_tasks": pipeline_result.pending_tasks,
            "finish_reason": "error",
        }
    else:
        outcome = {
            "response": (
                pipeline_result.response or pipeline_result.error or "Pipeline finished without a report."
                if pipeline_result else "Pipeline failed with no response."
            ),
            "status": pipeline_result.status if pipeline_result else "incomplete",
            "pending_tasks": pipeline_result.pending_tasks if pipeline_result else [],
            "finish_reason": pipeline_result.finish_reason if pipeline_result else "error",
        }

    model_latency_ms = round((time.monotonic() - model_call_start) * 1000, 1)
    queue_ms = round((model_call_start - queue_start) * 1000, 1)
    log = logger.info if outcome["status"] == "completed" else logger.warning
    log(
        "pipeline run finished",
        extra={"fields": {"request_id": request_id, "session_id": session_id, "model": request_model, "duration_ms": round((time.monotonic() - queue_start) * 1000, 1), "queue_ms": queue_ms, "model_latency_ms": model_latency_ms, "status": outcome["status"], "finish_reason": outcome["finish_reason"], "pending_task_count": len(outcome["pending_tasks"]), "pending_tasks": outcome["pending_tasks"], "verdict": pipeline_result.verdict if pipeline_result else None, "stage_timings": pipeline_result.stage_timings if pipeline_result else {}}},
    )
    trace_event(
        run_id, session_id, "run_finish",
        model=request_model, status=outcome["status"],
        finish_reason=outcome["finish_reason"],
        duration_ms=round((time.monotonic() - queue_start) * 1000, 1),
        queue_ms=queue_ms, model_latency_ms=model_latency_ms,
        verdict=pipeline_result.verdict if pipeline_result else None,
        stage_timings=pipeline_result.stage_timings if pipeline_result else {},
    )

    return ChatResponse(session_id=session_id, model=request_model, **outcome)
