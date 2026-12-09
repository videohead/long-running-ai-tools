from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from task_platform.contracts import SmokeTaskInput, SmokeTaskOutput

TaskStatus = Literal["cancelled", "completed", "failed", "queued", "running"]


def utc_now() -> datetime:
    return datetime.now(UTC)


class IdentityContext(BaseModel):
    actor_id: str = Field(min_length=1, max_length=128)
    subject_id: str = Field(min_length=1, max_length=128)


class SubmitTaskRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=128)
    task: SmokeTaskInput
    admission_pause_seconds: float = Field(default=0, ge=0, le=30)


class TaskRecord(BaseModel):
    platform_task_id: str
    backend_run_id: str | None = None
    actor_id: str
    subject_id: str
    idempotency_key: str
    request_digest: str
    task: SmokeTaskInput
    created_at: datetime


class BackendTaskView(BaseModel):
    backend_run_id: str
    status: TaskStatus
    output: SmokeTaskOutput | None = None
    error: str | None = None


class BackendLogEntry(BaseModel):
    occurred_at: datetime
    level: str
    message: str
    attempt: int | None = None
    retry_count: int | None = None
    structured: dict[str, object] | None = None


class BackendTrace(BaseModel):
    backend_run_id: str
    status: TaskStatus
    error: str | None = None
    logs: list[BackendLogEntry]


class TaskView(BaseModel):
    platform_task_id: str
    status: TaskStatus
    created_at: datetime
    output: SmokeTaskOutput | None = None
    error: str | None = None


class TaskEvent(BaseModel):
    event_id: str
    platform_task_id: str
    event_type: str
    occurred_at: datetime
    payload: dict[str, object] = Field(default_factory=dict)


class TaskEventPage(BaseModel):
    events: list[TaskEvent]


class TaskTrace(BaseModel):
    platform_task_id: str
    correlation_id: str
    actor_id: str
    subject_id: str
    created_at: datetime
    task: SmokeTaskInput
    gateway_events: list[TaskEvent]
    backend: BackendTrace


class SubmitTaskResponse(BaseModel):
    platform_task_id: str
    status: TaskStatus
    duplicate: bool


class CancelTaskResponse(BaseModel):
    platform_task_id: str
    accepted: bool
