from contextlib import AbstractAsyncContextManager
from typing import Protocol

from task_platform.contracts import SmokeTaskInput
from task_platform.gateway.models import (
    BackendTaskView,
    BackendTrace,
    TaskEvent,
    TaskRecord,
)


class TaskBackend(Protocol):
    async def submit(self, task: SmokeTaskInput) -> str: ...

    async def get(self, backend_run_id: str) -> BackendTaskView: ...

    async def trace(self, backend_run_id: str) -> BackendTrace: ...

    async def cancel(self, backend_run_id: str) -> None: ...


class TaskRepository(Protocol):
    async def initialize(self) -> None: ...

    def admission_lock(
        self, subject_id: str, idempotency_key: str
    ) -> AbstractAsyncContextManager[None]: ...

    async def find_idempotent(
        self, subject_id: str, idempotency_key: str
    ) -> TaskRecord | None: ...

    async def create(self, record: TaskRecord, event: TaskEvent) -> None: ...

    async def bind_backend(
        self, platform_task_id: str, backend_run_id: str, event: TaskEvent
    ) -> None: ...

    async def append_event(self, event: TaskEvent) -> None: ...

    async def get(self, platform_task_id: str) -> TaskRecord | None: ...

    async def list_events(self, platform_task_id: str) -> list[TaskEvent]: ...
