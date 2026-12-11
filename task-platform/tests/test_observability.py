import asyncio

import pytest
from psycopg import OperationalError

from task_platform.observability import TimelineRecorder, classify_failure
from task_platform.observability import FailureClassification


@pytest.mark.parametrize(
    ("error", "category", "retryable", "ambiguous"),
    [
        (asyncio.CancelledError(), "cancelled", False, False),
        (TimeoutError(), "timeout", True, True),
        (PermissionError(), "policy_denied", False, False),
        (ConnectionError(), "dependency_unavailable", True, False),
        (OperationalError(), "dependency_unavailable", True, False),
        (TypeError(), "execution_bug", False, False),
        (RuntimeError(), "unknown", False, True),
    ],
)
def test_classify_failure(
    error: BaseException,
    category: str,
    retryable: bool,
    ambiguous: bool,
) -> None:
    classification = classify_failure(error)

    assert classification.category == category
    assert classification.retryable is retryable
    assert classification.outcome_ambiguous is ambiguous


def test_timeline_records_duration_and_correlation() -> None:
    timeline = TimelineRecorder("request-123")
    started_at = timeline.started("engine.test")
    timeline.finished("engine.test", started_at)

    trace = timeline.trace()

    assert trace.schema_version == "1"
    assert trace.correlation_id == "request-123"
    assert trace.timeline[-1].duration_ms is not None
    assert trace.workflow_run_id is None


def test_explicit_engine_classification_is_preserved() -> None:
    error = RuntimeError("wrapped engine failure")
    error.failure_classification = FailureClassification(
        category="timeout",
        code="agent_framework.planner_timeout",
        retryable=True,
        outcome_ambiguous=False,
        summary="Planner timed out before host work started.",
    )

    classification = classify_failure(error)

    assert classification.code == "agent_framework.planner_timeout"
    assert classification.retryable is True
    assert classification.outcome_ambiguous is False