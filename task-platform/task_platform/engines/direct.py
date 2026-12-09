import asyncio

from task_platform.contracts import SmokeTaskInput, SmokeTaskOutput
from task_platform.observability import TimelineRecorder


class DirectExecutionEngine:
    async def execute(self, request: SmokeTaskInput) -> SmokeTaskOutput:
        timeline = TimelineRecorder(request.request_id)
        started_at = timeline.started("engine.direct.normalize")
        if request.delay_seconds:
            await asyncio.sleep(request.delay_seconds)
        if request.failure_mode == "connection":
            raise ConnectionError("injected dependency failure")
        if request.failure_mode == "policy":
            raise PermissionError("injected policy failure")
        if request.failure_mode == "timeout":
            raise TimeoutError("injected timeout")
        normalized_message = request.message.strip().lower()
        timeline.finished("engine.direct.normalize", started_at)
        return SmokeTaskOutput(
            request_id=request.request_id,
            normalized_message=normalized_message,
            engine="direct",
            trace=timeline.trace(),
        )
