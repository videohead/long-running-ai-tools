import pytest
import asyncio

from task_platform.contracts import SmokeTaskInput
from task_platform.gateway.errors import (
    BackendUnavailableError,
    IdempotencyConflictError,
    TaskAccessDeniedError,
)
from task_platform.gateway.models import IdentityContext, SubmitTaskRequest
from task_platform.gateway.service import TaskGatewayService
from task_platform.gateway.testing import FakeTaskBackend, InMemoryTaskRepository


def identity(subject_id: str = "user-a") -> IdentityContext:
    return IdentityContext(actor_id="maf", subject_id=subject_id)


def submission(message: str = "Hello") -> SubmitTaskRequest:
    return SubmitTaskRequest(
        idempotency_key="turn-1",
        task=SmokeTaskInput(
            request_id="request-1",
            message=message,
            engine="direct",
        ),
    )


def langgraph_submission() -> SubmitTaskRequest:
    return SubmitTaskRequest(
        idempotency_key="child-1",
        task=SmokeTaskInput(
            request_id="child-request-1",
            message=" Normalize Me ",
            workflow="langgraph_v1",
            graph_name="normalize_text",
            engine="langgraph",
            subject_id="user-a",
            chat_id="chat-a",
            parent_run_id="run-a",
            parent_task_id="maf-task-a",
        ),
    )


def test_admission_pause_is_bounded() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        SubmitTaskRequest(
            idempotency_key="bounded",
            task=SmokeTaskInput(request_id="bounded", message="bounded"),
            admission_pause_seconds=31,
        )


@pytest.mark.asyncio
async def test_submit_get_events_and_cancel() -> None:
    backend = FakeTaskBackend()
    service = TaskGatewayService(InMemoryTaskRepository(), backend)

    submitted = await service.submit(identity(), submission())
    view = await service.get(identity(), submitted.platform_task_id)
    events = await service.events(identity(), submitted.platform_task_id)
    cancelled = await service.cancel(identity(), submitted.platform_task_id)
    cancelled_view = await service.get(identity(), submitted.platform_task_id)
    trace = await service.trace(identity(), submitted.platform_task_id)

    assert submitted.status == "queued"
    assert view.status == "completed"
    assert view.output is not None
    assert [event.event_type for event in events.events] == [
        "task.admission_started",
        "task.admitted",
        "task.completed",
    ]
    assert cancelled.accepted is True
    assert cancelled_view.status == "cancelled"
    assert trace.correlation_id == "request-1"
    assert trace.subject_id == "user-a"
    assert trace.backend.status == "cancelled"
    post_cancel_events = await service.events(identity(), submitted.platform_task_id)
    assert [event.event_type for event in post_cancel_events.events] == [
        "task.admission_started",
        "task.admitted",
        "task.cancel_requested",
        "task.cancelled",
    ]


@pytest.mark.asyncio
async def test_idempotent_submit_does_not_trigger_twice() -> None:
    backend = FakeTaskBackend()
    service = TaskGatewayService(InMemoryTaskRepository(), backend)

    first = await service.submit(identity(), submission())
    second = await service.submit(identity(), submission())

    assert second.platform_task_id == first.platform_task_id
    assert second.duplicate is True
    assert backend.submissions == 1


@pytest.mark.asyncio
async def test_langgraph_trace_preserves_parent_lineage() -> None:
    service = TaskGatewayService(InMemoryTaskRepository(), FakeTaskBackend())

    submitted = await service.submit(identity(), langgraph_submission())
    trace = await service.trace(identity(), submitted.platform_task_id)

    assert trace.task.chat_id == "chat-a"
    assert trace.task.parent_run_id == "run-a"
    assert trace.task.parent_task_id == "maf-task-a"
    assert trace.correlation_id == "child-request-1"


@pytest.mark.asyncio
async def test_idempotency_key_rejects_different_task() -> None:
    service = TaskGatewayService(InMemoryTaskRepository(), FakeTaskBackend())
    await service.submit(identity(), submission())

    with pytest.raises(IdempotencyConflictError):
        await service.submit(identity(), submission(message="Different"))


@pytest.mark.asyncio
async def test_other_subject_cannot_discover_task() -> None:
    service = TaskGatewayService(InMemoryTaskRepository(), FakeTaskBackend())
    submitted = await service.submit(identity(), submission())

    with pytest.raises(TaskAccessDeniedError):
        await service.get(identity("user-b"), submitted.platform_task_id)

    with pytest.raises(TaskAccessDeniedError):
        await service.events(identity("user-b"), submitted.platform_task_id)

    with pytest.raises(TaskAccessDeniedError):
        await service.cancel(identity("user-b"), submitted.platform_task_id)


@pytest.mark.asyncio
async def test_idempotency_is_scoped_to_subject() -> None:
    backend = FakeTaskBackend()
    service = TaskGatewayService(InMemoryTaskRepository(), backend)

    first = await service.submit(identity("user-a"), submission())
    second = await service.submit(identity("user-b"), submission())

    assert first.platform_task_id != second.platform_task_id
    assert backend.submissions == 2


@pytest.mark.asyncio
async def test_concurrent_idempotent_submit_triggers_once() -> None:
    backend = FakeTaskBackend()
    service = TaskGatewayService(InMemoryTaskRepository(), backend)

    first, second = await asyncio.gather(
        service.submit(identity(), submission()),
        service.submit(identity(), submission()),
    )

    assert first.platform_task_id == second.platform_task_id
    assert backend.submissions == 1


@pytest.mark.asyncio
async def test_failed_backend_admission_retains_traceable_platform_task() -> None:
    class UnavailableBackend(FakeTaskBackend):
        async def submit(self, task: SmokeTaskInput) -> str:
            raise BackendUnavailableError("unavailable")

    repository = InMemoryTaskRepository()
    service = TaskGatewayService(repository, UnavailableBackend())

    with pytest.raises(BackendUnavailableError) as raised:
        await service.submit(identity(), submission())

    platform_task_id = raised.value.platform_task_id
    assert platform_task_id is not None
    record = await repository.get(platform_task_id)
    assert record is not None
    assert record.backend_run_id is None
    events = await repository.list_events(platform_task_id)
    assert [event.event_type for event in events] == [
        "task.admission_started",
        "task.admission_failed",
    ]