import asyncio
import logging
from os import environ

from task_platform.engines.langgraph import LangGraphExecutionEngine
from task_platform.hatchet_app import hatchet, smoke_task
from task_platform.reassignment import reassignment_probe


async def prepare() -> None:
    await LangGraphExecutionEngine().setup()


def main() -> None:
    logging.basicConfig(level=environ.get("TASK_PLATFORM_LOG_LEVEL", "INFO"))
    asyncio.run(prepare())
    worker = hatchet.worker(
        environ.get("TASK_PLATFORM_WORKER_NAME", "core-services-test-worker-a"),
        slots=2,
        workflows=[smoke_task, reassignment_probe],
    )
    worker.start()


if __name__ == "__main__":
    main()
