import argparse
import asyncio
from uuid import uuid4

from hatchet_sdk import ClientConfig, ClientTLSConfig, Hatchet

from task_platform.contracts import SmokeTaskInput, SmokeTaskOutput


async def run(engine: str, failure_mode: str) -> SmokeTaskOutput:
    config = ClientConfig(
        token=environ_token(),
        host_port="127.0.0.1:17077",
        server_url="http://127.0.0.1:18888",
        namespace="core_services_test",
        tls_config=ClientTLSConfig(strategy="none"),
    )
    client = Hatchet(config)
    stub = client.stubs.task(
        name="core-services-smoke-v1",
        input_validator=SmokeTaskInput,
        output_validator=SmokeTaskOutput,
    )
    request = SmokeTaskInput(
        request_id=f"smoke-{engine}-{uuid4()}",
        message="  Durable Hello  ",
        engine=engine,
        failure_mode=failure_mode,
    )
    return await stub.aio_run(input=request)


def environ_token() -> str:
    from os import environ

    return environ["HATCHET_TRIGGER_TOKEN"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", choices=("direct", "langgraph"), required=True)
    parser.add_argument(
        "--failure-mode",
        choices=("connection", "none", "policy", "timeout"),
        default="none",
    )
    args = parser.parse_args()
    result = asyncio.run(run(args.engine, args.failure_mode))
    print(result.model_dump_json())


if __name__ == "__main__":
    main()
