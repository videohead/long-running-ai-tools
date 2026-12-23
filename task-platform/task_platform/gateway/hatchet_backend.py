from json import JSONDecodeError, loads

import grpc
from hatchet_sdk import ClientConfig, ClientTLSConfig, Hatchet
from hatchet_sdk.exceptions import IdempotencyCollisionError
from urllib3.exceptions import HTTPError

from task_platform.contracts import SmokeTaskInput, SmokeTaskOutput
from task_platform.gateway.errors import BackendUnavailableError
from task_platform.gateway.models import (
    BackendLogEntry,
    BackendTaskView,
    BackendTrace,
    TaskStatus,
)

STATUS_MAP: dict[str, TaskStatus] = {
    "CANCELLED": "cancelled",
    "COMPLETED": "completed",
    "FAILED": "failed",
    "QUEUED": "queued",
    "RUNNING": "running",
}


class HatchetTaskBackend:
    def __init__(self, token: str) -> None:
        config = ClientConfig(
            token=token,
            host_port="127.0.0.1:17077",
            server_url="http://127.0.0.1:18888",
            namespace="core_services_test",
            tls_config=ClientTLSConfig(strategy="none"),
        )
        self.client = Hatchet(config)
        self.stub = self.client.stubs.task(
            name="core-services-smoke-v1",
            input_validator=SmokeTaskInput,
            output_validator=SmokeTaskOutput,
        )

    async def submit(self, task: SmokeTaskInput) -> str:
        # Surface a human-readable run name in the Hatchet UI. The engine maps
        # additional_metadata["name"] to the run's display_name, so each step /
        # agent / objective shows up as a readable label instead of the static
        # service workflow name. Falls back to the workflow name when unset.
        metadata: dict[str, str] = {
            "workflow": task.workflow,
            "request_id": task.request_id,
        }
        if task.chat_id:
            metadata["chat_id"] = task.chat_id
        display = (task.display_name or "").strip()
        if display:
            metadata["name"] = display[:200]
        # Human-readable fields so the dashboard is scannable next to the opaque
        # auto-injected `traceparent` hex and the agent-v1 session hash. A person
        # should be able to read objective / step / agent / model without
        # decoding any ids.
        objective = " ".join((task.message or "").split()[:10]).strip()
        if objective:
            metadata["objective"] = objective[:160]
        if task.model:
            metadata["model"] = str(task.model)[:120]
        if task.subject_id:
            metadata["subject"] = str(task.subject_id)[:80]
        try:
            reference = await self.stub.aio_run(
                input=task,
                wait_for_result=False,
                additional_metadata=metadata,
            )
        except IdempotencyCollisionError as collision:
            return collision.existing_run_external_id
        except (grpc.RpcError, HTTPError, OSError) as error:
            raise BackendUnavailableError("Hatchet admission is unavailable.") from error
        return reference.workflow_run_id

    async def get(self, backend_run_id: str) -> BackendTaskView:
        try:
            details = await self.client.runs.aio_get_details(backend_run_id)
        except (grpc.RpcError, HTTPError, OSError) as error:
            raise BackendUnavailableError("Hatchet status is unavailable.") from error
        output: SmokeTaskOutput | None = None
        error: str | None = None
        for task_run in details.task_runs.values():
            if task_run.output is not None:
                output = SmokeTaskOutput.model_validate(task_run.output)
            if task_run.error:
                error = task_run.error
        return BackendTaskView(
            backend_run_id=backend_run_id,
            status=STATUS_MAP[details.status],
            output=output,
            error=error,
        )

    async def cancel(self, backend_run_id: str) -> None:
        try:
            await self.client.runs.aio_cancel(backend_run_id)
        except (grpc.RpcError, HTTPError, OSError) as error:
            raise BackendUnavailableError("Hatchet cancellation is unavailable.") from error

    async def trace(self, backend_run_id: str) -> BackendTrace:
        try:
            details = await self.client.runs.aio_get_details(backend_run_id)
        except (grpc.RpcError, HTTPError, OSError) as error:
            raise BackendUnavailableError("Hatchet trace is unavailable.") from error
        entries: list[BackendLogEntry] = []
        error: str | None = None
        for task_run in details.task_runs.values():
            if task_run.error:
                error = task_run.error
            for line in await self.client.logs.aio_list(task_run.external_id):
                structured: dict[str, object] | None = None
                try:
                    parsed = loads(line.message)
                    if isinstance(parsed, dict):
                        structured = parsed
                except (JSONDecodeError, TypeError):
                    pass
                entries.append(
                    BackendLogEntry(
                        occurred_at=line.created_at,
                        level=str(line.level),
                        message=line.message,
                        attempt=line.attempt,
                        retry_count=line.retry_count,
                        structured=structured,
                    )
                )
        entries.sort(key=lambda entry: entry.occurred_at)
        return BackendTrace(
            backend_run_id=backend_run_id,
            status=STATUS_MAP[details.status],
            error=error,
            logs=entries,
        )
