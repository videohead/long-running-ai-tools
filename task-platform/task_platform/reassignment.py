import asyncio
from datetime import timedelta
from os import environ
from typing import TypedDict

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from hatchet_sdk import Context

from task_platform.hatchet_app import hatchet


class ReassignmentProbeInput(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    first_attempt_wait_seconds: float = Field(default=120, ge=40, le=180)


class ReassignmentProbeOutput(BaseModel):
    request_id: str
    worker_id: str
    attempt_number: int
    retry_count: int
    checkpoint_recovered: bool


class ReassignmentState(TypedDict):
    request_id: str
    prepared: bool


def prepare_checkpoint(state: ReassignmentState) -> dict[str, bool]:
    return {"prepared": True}


def checkpoint_graph():
    builder = StateGraph(ReassignmentState)
    builder.add_node("prepare", prepare_checkpoint)
    builder.add_edge(START, "prepare")
    builder.add_edge("prepare", END)
    return builder


@hatchet.task(
    name="core-services-reassignment-probe-v1",
    input_validator=ReassignmentProbeInput,
    execution_timeout=timedelta(minutes=4),
    retries=0,
    max_reassignments_allowed=1,
)
async def reassignment_probe(
    input: ReassignmentProbeInput,
    ctx: Context,
) -> ReassignmentProbeOutput:
    database_url = environ["CHECKPOINT_DATABASE_URL"]
    config = {"configurable": {"thread_id": f"reassign:{input.request_id}"}}

    async with AsyncPostgresSaver.from_conn_string(database_url) as checkpointer:
        graph = checkpoint_graph().compile(checkpointer=checkpointer)
        if ctx.attempt_number == 1:
            result = await graph.ainvoke(
                {"request_id": input.request_id, "prepared": False},
                config,
            )
            ctx.log(
                {
                    "event": "reassignment.checkpoint_written",
                    "correlation_id": input.request_id,
                    "worker_id": ctx.worker_id,
                    "attempt_number": ctx.attempt_number,
                    "retry_count": ctx.retry_count,
                    "prepared": result["prepared"],
                }
            )
            await asyncio.sleep(input.first_attempt_wait_seconds)
            recovered = result["prepared"]
        else:
            snapshot = await graph.aget_state(config)
            recovered = bool(snapshot.values.get("prepared"))
            ctx.log(
                {
                    "event": "reassignment.checkpoint_recovered",
                    "correlation_id": input.request_id,
                    "worker_id": ctx.worker_id,
                    "attempt_number": ctx.attempt_number,
                    "retry_count": ctx.retry_count,
                    "checkpoint_recovered": recovered,
                }
            )
            if not recovered:
                raise RuntimeError("Reassigned attempt could not recover its checkpoint.")

    ctx.log(
        {
            "event": "reassignment.completing",
            "correlation_id": input.request_id,
            "worker_id": ctx.worker_id,
            "attempt_number": ctx.attempt_number,
            "retry_count": ctx.retry_count,
            "checkpoint_recovered": recovered,
        }
    )
    return ReassignmentProbeOutput(
        request_id=input.request_id,
        worker_id=ctx.worker_id,
        attempt_number=ctx.attempt_number,
        retry_count=ctx.retry_count,
        checkpoint_recovered=recovered,
    )