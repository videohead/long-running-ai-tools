from contextlib import asynccontextmanager
from hmac import compare_digest
from os import environ

from fastapi import Depends, FastAPI, Header, HTTPException, status
from psycopg import OperationalError

from task_platform.gateway.errors import (
    BackendUnavailableError,
    DatabaseUnavailableError,
    IdempotencyConflictError,
    TaskAccessDeniedError,
    TaskNotFoundError,
)
from task_platform.gateway.hatchet_backend import HatchetTaskBackend
from task_platform.gateway.models import (
    CancelTaskResponse,
    IdentityContext,
    SubmitTaskRequest,
    SubmitTaskResponse,
    TaskEventPage,
    TaskTrace,
    TaskView,
)
from task_platform.gateway.postgres import PostgresTaskRepository
from task_platform.gateway.service import TaskGatewayService

repository = PostgresTaskRepository(environ["GATEWAY_DATABASE_URL"])
backend = HatchetTaskBackend(environ["HATCHET_TRIGGER_TOKEN"])
service = TaskGatewayService(repository, backend)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await repository.initialize()
    yield


app = FastAPI(title="Task Gateway", version="0.1.0", lifespan=lifespan)


def identity(
    authorization: str | None = Header(default=None),
    x_actor_id: str | None = Header(default=None),
    x_subject_id: str | None = Header(default=None),
) -> IdentityContext:
    expected = f"Bearer {environ['TASK_GATEWAY_SERVICE_TOKEN']}"
    if (
        authorization is None
        or x_actor_id is None
        or x_subject_id is None
        or not compare_digest(authorization, expected)
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    return IdentityContext(actor_id=x_actor_id, subject_id=x_subject_id)


@app.exception_handler(TaskNotFoundError)
async def task_not_found(_, __):
    return _error_response(status.HTTP_404_NOT_FOUND, "task_not_found")


@app.exception_handler(TaskAccessDeniedError)
async def task_access_denied(_, __):
    return _error_response(status.HTTP_404_NOT_FOUND, "task_not_found")


@app.exception_handler(IdempotencyConflictError)
async def idempotency_conflict(_, __):
    return _error_response(status.HTTP_409_CONFLICT, "idempotency_conflict")


@app.exception_handler(BackendUnavailableError)
async def backend_unavailable(_, error: BackendUnavailableError):
    return _error_response(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "backend.hatchet_unavailable",
        platform_task_id=error.platform_task_id,
    )


@app.exception_handler(OperationalError)
async def database_unavailable(_, __):
    return _error_response(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "gateway.database_unavailable",
    )


@app.exception_handler(DatabaseUnavailableError)
async def database_unavailable_after_admission(_, error: DatabaseUnavailableError):
    return _error_response(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "gateway.database_unavailable",
        platform_task_id=error.platform_task_id,
    )


def _error_response(
    status_code: int,
    code: str,
    *,
    platform_task_id: str | None = None,
):
    from fastapi.responses import JSONResponse

    detail = {"code": code}
    if platform_task_id is not None:
        detail["platform_task_id"] = platform_task_id
    return JSONResponse(status_code=status_code, content={"detail": detail})


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/tasks", response_model=SubmitTaskResponse, status_code=202)
async def submit_task(
    request: SubmitTaskRequest,
    caller: IdentityContext = Depends(identity),
) -> SubmitTaskResponse:
    return await service.submit(caller, request)


@app.get("/v1/tasks/{platform_task_id}", response_model=TaskView)
async def get_task(
    platform_task_id: str,
    caller: IdentityContext = Depends(identity),
) -> TaskView:
    return await service.get(caller, platform_task_id)


@app.get("/v1/tasks/{platform_task_id}/events", response_model=TaskEventPage)
async def get_task_events(
    platform_task_id: str,
    caller: IdentityContext = Depends(identity),
) -> TaskEventPage:
    return await service.events(caller, platform_task_id)


@app.get("/v1/tasks/{platform_task_id}/trace", response_model=TaskTrace)
async def get_task_trace(
    platform_task_id: str,
    caller: IdentityContext = Depends(identity),
) -> TaskTrace:
    return await service.trace(caller, platform_task_id)


@app.post("/v1/tasks/{platform_task_id}/cancel", response_model=CancelTaskResponse)
async def cancel_task(
    platform_task_id: str,
    caller: IdentityContext = Depends(identity),
) -> CancelTaskResponse:
    return await service.cancel(caller, platform_task_id)