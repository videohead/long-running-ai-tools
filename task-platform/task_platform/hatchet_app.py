from datetime import timedelta
from json import dumps

from hatchet_sdk import Context, Hatchet, TTLBasedIdempotencyConfig

from task_platform.contracts import SmokeTaskInput, SmokeTaskOutput
from task_platform.engines.agent_framework import AgentFrameworkClient
from task_platform.engines import DirectExecutionEngine, ExecutionEngine
from task_platform.engines.langgraph import LangGraphExecutionEngine, graph_engine_for
from task_platform.observability import TimelineRecorder, classify_failure

hatchet = Hatchet()


def engine_for(request: SmokeTaskInput) -> ExecutionEngine:
    if request.engine == "langgraph":
        return LangGraphExecutionEngine()
    return DirectExecutionEngine()


@hatchet.task(
    name="core-services-smoke-v1",
    input_validator=SmokeTaskInput,
    execution_timeout=timedelta(hours=24),
    retries=0,
    max_reassignments_allowed=1,
    idempotency=TTLBasedIdempotencyConfig(
        key_expression="input.request_id",
        ttl=timedelta(days=1),
    ),
)
async def smoke_task(input: SmokeTaskInput, ctx: Context) -> SmokeTaskOutput:
    timeline = TimelineRecorder(input.request_id)
    started_at = timeline.started(
        "hatchet.task.execute",
        detail=f"engine={input.engine}",
    )
    runtime = {
        "workflow_run_id": ctx.workflow_run_id,
        "task_run_id": ctx.task_run_id,
        "worker_id": ctx.worker_id,
        "attempt_number": ctx.attempt_number,
        "retry_count": ctx.retry_count,
        "chat_id": input.chat_id,
        "parent_run_id": input.parent_run_id,
        "parent_task_id": input.parent_task_id,
    }
    ctx.log(
        {
            "event": "execution.started",
            "correlation_id": input.request_id,
            "engine": input.engine,
            **runtime,
        }
    )
    try:
        if input.workflow == "agent_v1":
            result = await AgentFrameworkClient().execute(input)
        elif input.workflow == "langgraph_v1":
            result = await graph_engine_for(input).execute(input)
        else:
            result = await engine_for(input).execute(input)
    except BaseException as error:
        classification = classify_failure(error)
        timeline.finished(
            "hatchet.task.execute",
            started_at,
            failed=True,
            detail=classification.code,
        )
        ctx.log(
            {
                "event": "execution.failed",
                "correlation_id": input.request_id,
                "engine": input.engine,
                **runtime,
                "failure": classification.model_dump(mode="json"),
                "timeline": [
                    event.model_dump(mode="json") for event in timeline.events
                ],
            }
        )
        error.add_note(
            "task_platform_failure="
            + dumps(classification.model_dump(mode="json"), separators=(",", ":"))
        )
        raise

    timeline.finished("hatchet.task.execute", started_at)
    result.trace.workflow_run_id = ctx.workflow_run_id
    result.trace.task_run_id = ctx.task_run_id
    result.trace.worker_id = ctx.worker_id
    result.trace.attempt_number = ctx.attempt_number
    result.trace.retry_count = ctx.retry_count
    result.trace.timeline = [
        timeline.events[0],
        *result.trace.timeline,
        timeline.events[-1],
    ]
    result.trace.emitted_at = timeline.trace().emitted_at
    ctx.log(
        {
            "event": "execution.completed",
            "correlation_id": input.request_id,
            "engine": input.engine,
            **runtime,
            "timeline": [
                event.model_dump(mode="json") for event in result.trace.timeline
            ],
        }
    )
    return result
