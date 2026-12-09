from typing import Protocol

from task_platform.contracts import SmokeTaskInput, SmokeTaskOutput


class ExecutionEngine(Protocol):
    async def execute(self, request: SmokeTaskInput) -> SmokeTaskOutput: ...
