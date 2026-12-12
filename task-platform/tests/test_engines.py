import pytest
from pydantic import ValidationError

from task_platform.contracts import GraphName, SmokeTaskInput
from task_platform.engines.langgraph import graph_engine_for
from task_platform.engines.direct import DirectExecutionEngine
from task_platform.engines.retrieval_answer import RetrievalAnswerEngine


@pytest.mark.asyncio
async def test_direct_engine_normalizes_message() -> None:
    request = SmokeTaskInput(
        request_id="test-direct",
        message="  Durable Hello  ",
        engine="direct",
    )

    result = await DirectExecutionEngine().execute(request)

    assert result.normalized_message == "durable hello"
    assert result.engine == "direct"
    assert result.checkpoint_thread_id is None
    assert [event.status for event in result.trace.timeline] == [
        "started",
        "completed",
    ]
    assert result.trace.correlation_id == request.request_id


def test_delay_is_bounded() -> None:
    with pytest.raises(ValidationError):
        SmokeTaskInput(
            request_id="test-delay",
            message="delay",
            delay_seconds=61,
        )


def test_agent_task_message_supports_detailed_delegations() -> None:
    request = SmokeTaskInput(
        request_id="detailed-delegation",
        message="x" * 20_000,
        workflow="agent_v1",
        session_id="session-a",
        subject_id="user-a",
    )

    assert len(request.message) == 20_000

    with pytest.raises(ValidationError):
        SmokeTaskInput(
            request_id="oversized-delegation",
            message="x" * 20_001,
            workflow="agent_v1",
            session_id="session-a",
            subject_id="user-a",
        )


def test_langgraph_v1_requires_allowlisted_graph_and_subject(monkeypatch) -> None:
    with pytest.raises(ValidationError):
        SmokeTaskInput(
            request_id="graph-missing",
            message="Normalize me",
            workflow="langgraph_v1",
        )

    request = SmokeTaskInput(
        request_id="graph-ok",
        message="Normalize me",
        workflow="langgraph_v1",
        graph_name="normalize_text",
        subject_id="user-a",
        chat_id="chat-a",
        parent_run_id="run-a",
        parent_task_id="task-a",
    )

    monkeypatch.setenv("CHECKPOINT_DATABASE_URL", "postgresql://test")
    engine = graph_engine_for(request)
    assert engine.__class__.__name__ == "LangGraphExecutionEngine"


def test_retrieval_graph_requires_scope_and_is_registered(monkeypatch) -> None:
    fields = {
        "request_id": "retrieval-test",
        "message": "How is the project validated?",
        "workflow": "langgraph_v1",
        "graph_name": GraphName.RETRIEVAL_ANSWER,
        "subject_id": "user-a",
        "chat_id": "chat-a",
        "parent_run_id": "run-a",
        "parent_task_id": "task-a",
    }
    with pytest.raises(ValidationError, match="requires at least one retrieval scope"):
        SmokeTaskInput(**fields)

    request = SmokeTaskInput(
        **fields,
        retrieval_scopes=[{"type": "project", "id": "audiobrain"}],
    )
    monkeypatch.setenv("CHECKPOINT_DATABASE_URL", "postgresql://test")

    engine = graph_engine_for(request)

    assert isinstance(engine, RetrievalAnswerEngine)
