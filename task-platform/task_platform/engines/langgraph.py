from os import environ
from typing import TypedDict

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph

from task_platform.contracts import SmokeTaskInput, SmokeTaskOutput
from task_platform.observability import TimelineRecorder


class SmokeGraphState(TypedDict):
    message: str
    normalized_message: str


def normalize(state: SmokeGraphState) -> dict[str, str]:
    return {"normalized_message": state["message"].strip().lower()}


class LangGraphExecutionEngine:
    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url or environ["CHECKPOINT_DATABASE_URL"]

    async def setup(self) -> None:
        async with AsyncPostgresSaver.from_conn_string(self.database_url) as checkpointer:
            await checkpointer.setup()

    async def execute(self, request: SmokeTaskInput) -> SmokeTaskOutput:
        timeline = TimelineRecorder(request.request_id)
        started_at = timeline.started("engine.langgraph.invoke")
        builder = StateGraph(SmokeGraphState)
        builder.add_node("normalize", normalize)
        builder.add_edge(START, "normalize")
        builder.add_edge("normalize", END)

        async with AsyncPostgresSaver.from_conn_string(self.database_url) as checkpointer:
            graph = builder.compile(checkpointer=checkpointer)
            result = await graph.ainvoke(
                {"message": request.message, "normalized_message": ""},
                {"configurable": {"thread_id": request.request_id}},
            )
        timeline.finished("engine.langgraph.invoke", started_at)

        trace = timeline.trace()
        trace.chat_id = request.chat_id
        trace.parent_run_id = request.parent_run_id
        trace.parent_task_id = request.parent_task_id
        return SmokeTaskOutput(
            request_id=request.request_id,
            workflow=request.workflow,
            graph_name=request.graph_name,
            normalized_message=result["normalized_message"],
            engine="langgraph",
            checkpoint_thread_id=request.request_id,
            trace=trace,
        )


GRAPH_REGISTRY = {
    "normalize_text": LangGraphExecutionEngine,
}


def graph_engine_for(request: SmokeTaskInput) -> LangGraphExecutionEngine:
    if request.graph_name is None:
        raise ValueError("A graph_name is required for langgraph_v1.")
    engine_type = GRAPH_REGISTRY.get(request.graph_name)
    if engine_type is None:
        raise ValueError(f"Unknown LangGraph workflow: {request.graph_name}")
    return engine_type()
