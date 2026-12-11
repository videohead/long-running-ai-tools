from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Literal

from pydantic import BaseModel
from psycopg import OperationalError

FailureCategory = Literal[
    "cancelled",
    "dependency_unavailable",
    "execution_bug",
    "invalid_request",
    "policy_denied",
    "rate_limited",
    "timeout",
    "unknown",
]


def utc_now() -> datetime:
    return datetime.now(UTC)


class TimelineEvent(BaseModel):
    stage: str
    status: Literal["completed", "failed", "started"]
    occurred_at: datetime
    duration_ms: int | None = None
    detail: str | None = None


class FailureClassification(BaseModel):
    category: FailureCategory
    code: str
    retryable: bool
    outcome_ambiguous: bool
    summary: str


class ExecutionTrace(BaseModel):
    schema_version: Literal["1"] = "1"
    correlation_id: str
    emitted_at: datetime
    workflow_run_id: str | None = None
    task_run_id: str | None = None
    worker_id: str | None = None
    attempt_number: int | None = None
    retry_count: int | None = None
    chat_id: str | None = None
    parent_run_id: str | None = None
    parent_task_id: str | None = None
    timeline: list[TimelineEvent]


def classify_failure(error: BaseException) -> FailureClassification:
    explicit = getattr(error, "failure_classification", None)
    if isinstance(explicit, FailureClassification):
        return explicit
    if isinstance(error, asyncio.CancelledError):
        return FailureClassification(
            category="cancelled",
            code="execution.cancelled",
            retryable=False,
            outcome_ambiguous=False,
            summary="Execution was cancelled.",
        )
    if isinstance(error, TimeoutError):
        return FailureClassification(
            category="timeout",
            code="execution.timeout",
            retryable=True,
            outcome_ambiguous=True,
            summary="Execution exceeded its time budget.",
        )
    if isinstance(error, PermissionError):
        return FailureClassification(
            category="policy_denied",
            code="execution.policy_denied",
            retryable=False,
            outcome_ambiguous=False,
            summary="Execution was denied by policy.",
        )
    if isinstance(error, (ConnectionError, OperationalError)):
        return FailureClassification(
            category="dependency_unavailable",
            code="dependency.unavailable",
            retryable=True,
            outcome_ambiguous=False,
            summary="A required dependency was unavailable.",
        )
    if isinstance(error, (TypeError, AssertionError)):
        return FailureClassification(
            category="execution_bug",
            code="execution.bug",
            retryable=False,
            outcome_ambiguous=False,
            summary="Execution failed because of an implementation defect.",
        )
    return FailureClassification(
        category="unknown",
        code="execution.unknown",
        retryable=False,
        outcome_ambiguous=True,
        summary="Execution failed for an unclassified reason.",
    )


@dataclass
class TimelineRecorder:
    correlation_id: str
    events: list[TimelineEvent] = field(default_factory=list)

    def started(self, stage: str, detail: str | None = None) -> float:
        self.events.append(
            TimelineEvent(
                stage=stage,
                status="started",
                occurred_at=utc_now(),
                detail=detail,
            )
        )
        return monotonic()

    def finished(
        self,
        stage: str,
        started_at: float,
        *,
        failed: bool = False,
        detail: str | None = None,
    ) -> None:
        self.events.append(
            TimelineEvent(
                stage=stage,
                status="failed" if failed else "completed",
                occurred_at=utc_now(),
                duration_ms=max(0, round((monotonic() - started_at) * 1000)),
                detail=detail,
            )
        )

    def trace(self) -> ExecutionTrace:
        return ExecutionTrace(
            correlation_id=self.correlation_id,
            emitted_at=utc_now(),
            timeline=list(self.events),
        )