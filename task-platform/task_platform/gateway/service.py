import asyncio
from hashlib import sha256
from os import environ
from uuid import uuid4

from psycopg import OperationalError

from task_platform.gateway.errors import (
    BackendUnavailableError,
    DatabaseUnavailableError,
    IdempotencyConflictError,
    TaskAccessDeniedError,
    TaskNotFoundError,
)
from task_platform.gateway.models import (
    CancelTaskResponse,
    IdentityContext,
    SubmitTaskRequest,
    SubmitTaskResponse,
    TaskEvent,
    TaskEventPage,
    TaskRecord,
    TaskTrace,
    TaskView,
    utc_now,
)
from task_platform.gateway.ports import TaskBackend, TaskRepository


def request_digest(request: SubmitTaskRequest) -> str:
    payload = request.task.model_dump_json(exclude_none=False)
    return sha256(payload.encode("utf-8")).hexdigest()


class TaskGatewayService:
    def __init__(self, repository: TaskRepository, backend: TaskBackend) -> None:
        self.repository = repository
        self.backend = backend

    async def submit(
        self, identity: IdentityContext, request: SubmitTaskRequest
    ) -> SubmitTaskResponse:
        digest = request_digest(request)
        async with self.repository.admission_lock(
            identity.subject_id, request.idempotency_key
        ):
            existing = await self.repository.find_idempotent(
                identity.subject_id, request.idempotency_key
            )
            if existing is not None:
                if existing.request_digest != digest:
                    raise IdempotencyConflictError(
                        "Idempotency key was already used with a different task."
                    )
                if existing.backend_run_id is not None:
                    backend_view = await self.backend.get(existing.backend_run_id)
                    return SubmitTaskResponse(
                        platform_task_id=existing.platform_task_id,
                        status=backend_view.status,
                        duplicate=True,
                    )
                return await self._admit_reserved(
                    existing,
                    duplicate=True,
                    admission_pause_seconds=request.admission_pause_seconds,
                )

            platform_task_id = str(uuid4())
            created_at = utc_now()
            record = TaskRecord(
                platform_task_id=platform_task_id,
                actor_id=identity.actor_id,
                subject_id=identity.subject_id,
                idempotency_key=request.idempotency_key,
                request_digest=digest,
                task=request.task,
                created_at=created_at,
            )
            event = TaskEvent(
                event_id=str(uuid4()),
                platform_task_id=platform_task_id,
                event_type="task.admission_started",
                occurred_at=created_at,
                payload={"actor_id": identity.actor_id},
            )
            await self.repository.create(record, event)
            return await self._admit_reserved(
                record,
                duplicate=False,
                admission_pause_seconds=request.admission_pause_seconds,
            )

    async def _admit_reserved(
        self,
        record: TaskRecord,
        *,
        duplicate: bool,
        admission_pause_seconds: float = 0,
    ) -> SubmitTaskResponse:
        try:
            backend_run_id = await self.backend.submit(record.task)
        except BackendUnavailableError as error:
            await self.repository.append_event(
                TaskEvent(
                    event_id=str(uuid4()),
                    platform_task_id=record.platform_task_id,
                    event_type="task.admission_failed",
                    occurred_at=utc_now(),
                    payload={
                        "code": "backend.hatchet_unavailable",
                        "retryable": True,
                        "outcome_ambiguous": False,
                    },
                )
            )
            raise BackendUnavailableError(
                str(error),
                platform_task_id=record.platform_task_id,
            ) from error
        if admission_pause_seconds and environ.get("TASK_GATEWAY_FAULT_INJECTION") == "true":
            await asyncio.sleep(admission_pause_seconds)
        try:
            await self.repository.bind_backend(
                record.platform_task_id,
                backend_run_id,
                TaskEvent(
                    event_id=str(uuid4()),
                    platform_task_id=record.platform_task_id,
                    event_type="task.admitted",
                    occurred_at=utc_now(),
                    payload={"backend_run_id": backend_run_id},
                ),
            )
        except OperationalError as error:
            raise DatabaseUnavailableError(
                "Gateway mapping persistence is unavailable after Hatchet admission.",
                platform_task_id=record.platform_task_id,
            ) from error
        return SubmitTaskResponse(
            platform_task_id=record.platform_task_id,
            status="queued",
            duplicate=duplicate,
        )

    async def get(self, identity: IdentityContext, platform_task_id: str) -> TaskView:
        record = await self._authorized_record(identity, platform_task_id)
        if record.backend_run_id is None:
            return TaskView(
                platform_task_id=record.platform_task_id,
                status="queued",
                created_at=record.created_at,
                error="admission_pending",
            )
        backend_view = await self.backend.get(record.backend_run_id)
        return TaskView(
            platform_task_id=record.platform_task_id,
            status=backend_view.status,
            created_at=record.created_at,
            output=backend_view.output,
            error=backend_view.error,
        )

    async def events(
        self, identity: IdentityContext, platform_task_id: str
    ) -> TaskEventPage:
        record = await self._authorized_record(identity, platform_task_id)
        persisted = await self.repository.list_events(platform_task_id)
        if record.backend_run_id is None:
            return TaskEventPage(events=persisted)
        backend_view = await self.backend.get(record.backend_run_id)
        projected = TaskEvent(
            event_id=f"backend:{record.backend_run_id}:{backend_view.status}",
            platform_task_id=platform_task_id,
            event_type=f"task.{backend_view.status}",
            occurred_at=utc_now(),
            payload={"authoritative_source": "hatchet"},
        )
        return TaskEventPage(events=[*persisted, projected])

    async def cancel(
        self, identity: IdentityContext, platform_task_id: str
    ) -> CancelTaskResponse:
        record = await self._authorized_record(identity, platform_task_id)
        if record.backend_run_id is None:
            raise TaskNotFoundError("Task has not been admitted to the backend.")
        await self.backend.cancel(record.backend_run_id)
        await self.repository.append_event(
            TaskEvent(
                event_id=str(uuid4()),
                platform_task_id=platform_task_id,
                event_type="task.cancel_requested",
                occurred_at=utc_now(),
                payload={"actor_id": identity.actor_id},
            )
        )
        return CancelTaskResponse(platform_task_id=platform_task_id, accepted=True)

    async def trace(
        self, identity: IdentityContext, platform_task_id: str
    ) -> TaskTrace:
        record = await self._authorized_record(identity, platform_task_id)
        events = await self.repository.list_events(platform_task_id)
        if record.backend_run_id is None:
            from task_platform.gateway.models import BackendTrace

            backend_trace = BackendTrace(
                backend_run_id="pending",
                status="queued",
                error="admission_pending",
                logs=[],
            )
        else:
            backend_trace = await self.backend.trace(record.backend_run_id)
        return TaskTrace(
            platform_task_id=record.platform_task_id,
            correlation_id=record.task.request_id,
            actor_id=record.actor_id,
            subject_id=record.subject_id,
            created_at=record.created_at,
            task=record.task,
            gateway_events=events,
            backend=backend_trace,
        )

    async def _authorized_record(
        self, identity: IdentityContext, platform_task_id: str
    ) -> TaskRecord:
        record = await self.repository.get(platform_task_id)
        if record is None:
            raise TaskNotFoundError("Task was not found.")
        if record.subject_id != identity.subject_id:
            raise TaskAccessDeniedError("Task is owned by another subject.")
        return record
