import asyncio
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

from task_platform.contracts import SmokeTaskInput, SmokeTaskOutput
from task_platform.engines.direct import DirectExecutionEngine
from task_platform.gateway.models import (
    BackendTaskView,
    BackendTrace,
    TaskEvent,
    TaskRecord,
)


class InMemoryTaskRepository:
    def __init__(self) -> None:
        self.records: dict[str, TaskRecord] = {}
        self.events: dict[str, list[TaskEvent]] = {}
        self.locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def initialize(self) -> None:
        return None

    @asynccontextmanager
    async def admission_lock(
        self, subject_id: str, idempotency_key: str
    ) -> AsyncIterator[None]:
        lock = self.locks.setdefault((subject_id, idempotency_key), asyncio.Lock())
        async with lock:
            yield

    async def find_idempotent(
        self, subject_id: str, idempotency_key: str
    ) -> TaskRecord | None:
        return next(
            (
                record
                for record in self.records.values()
                if record.subject_id == subject_id
                and record.idempotency_key == idempotency_key
            ),
            None,
        )

    async def create(self, record: TaskRecord, event: TaskEvent) -> None:
        self.records[record.platform_task_id] = record
        self.events[record.platform_task_id] = [event]

    async def bind_backend(
        self, platform_task_id: str, backend_run_id: str, event: TaskEvent
    ) -> None:
        self.records[platform_task_id].backend_run_id = backend_run_id
        self.events[platform_task_id].append(event)

    async def append_event(self, event: TaskEvent) -> None:
        self.events.setdefault(event.platform_task_id, []).append(event)

    async def get(self, platform_task_id: str) -> TaskRecord | None:
        return self.records.get(platform_task_id)

    async def list_events(self, platform_task_id: str) -> list[TaskEvent]:
        return list(self.events.get(platform_task_id, []))


class FakeTaskBackend:
    def __init__(self) -> None:
        self.tasks: dict[str, SmokeTaskInput] = {}
        self.cancelled: set[str] = set()
        self.submissions = 0

    async def submit(self, task: SmokeTaskInput) -> str:
        self.submissions += 1
        run_id = f"fake-run-{self.submissions}"
        self.tasks[run_id] = task
        return run_id

    async def get(self, backend_run_id: str) -> BackendTaskView:
        task = self.tasks[backend_run_id]
        if backend_run_id in self.cancelled:
            return BackendTaskView(backend_run_id=backend_run_id, status="cancelled")
        output = await DirectExecutionEngine().execute(task)
        return BackendTaskView(
            backend_run_id=backend_run_id,
            status="completed",
            output=output,
        )

    async def cancel(self, backend_run_id: str) -> None:
        self.cancelled.add(backend_run_id)

    async def trace(self, backend_run_id: str) -> BackendTrace:
        view = await self.get(backend_run_id)
        return BackendTrace(
            backend_run_id=backend_run_id,
            status=view.status,
            error=view.error,
            logs=[],
        )
