import argparse
import asyncio
from json import JSONDecodeError, loads
from os import environ

from hatchet_sdk import ClientConfig, ClientTLSConfig, Hatchet

from task_platform.reassignment import (
    ReassignmentProbeInput,
    ReassignmentProbeOutput,
)


def client() -> Hatchet:
    return Hatchet(
        ClientConfig(
            token=environ["HATCHET_TRIGGER_TOKEN"],
            host_port="127.0.0.1:17077",
            server_url="http://127.0.0.1:18888",
            namespace="core_services_test",
            tls_config=ClientTLSConfig(strategy="none"),
        )
    )


async def trigger(request_id: str, wait_seconds: float) -> None:
    hatchet = client()
    stub = hatchet.stubs.task(
        name="core-services-reassignment-probe-v1",
        input_validator=ReassignmentProbeInput,
        output_validator=ReassignmentProbeOutput,
    )
    reference = await stub.aio_run(
        input=ReassignmentProbeInput(
            request_id=request_id,
            first_attempt_wait_seconds=wait_seconds,
        ),
        wait_for_result=False,
    )
    print(reference.workflow_run_id)


async def inspect(run_id: str) -> None:
    hatchet = client()
    rest = await hatchet.runs.aio_get(run_id)
    details = await hatchet.runs.aio_get_details(run_id)
    task_run = next(iter(details.task_runs.values()), None)
    logs = []
    if task_run is not None:
        for line in await hatchet.logs.aio_list(task_run.external_id):
            structured = None
            try:
                parsed = loads(line.message)
                if isinstance(parsed, dict):
                    structured = parsed
            except (JSONDecodeError, TypeError):
                pass
            logs.append(
                {
                    "created_at": line.created_at.isoformat(),
                    "message": line.message,
                    "structured": structured,
                    "attempt": line.attempt,
                    "retry_count": line.retry_count,
                }
            )
    print(
        __import__("json").dumps(
            {
                "run_id": run_id,
                "status": details.status,
                "done": details.done,
                "output": task_run.output if task_run else None,
                "error": task_run.error if task_run else None,
                "events": [event.model_dump(mode="json") for event in rest.task_events],
                "tasks": [task.model_dump(mode="json") for task in rest.tasks],
                "logs": logs,
            },
            separators=(",", ":"),
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    trigger_parser = subparsers.add_parser("trigger")
    trigger_parser.add_argument("request_id")
    trigger_parser.add_argument("--wait-seconds", type=float, default=120)
    inspect_parser = subparsers.add_parser("inspect")
    inspect_parser.add_argument("run_id")
    args = parser.parse_args()
    if args.command == "trigger":
        asyncio.run(trigger(args.request_id, args.wait_seconds))
    else:
        asyncio.run(inspect(args.run_id))


if __name__ == "__main__":
    main()
