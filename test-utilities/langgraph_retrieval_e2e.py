"""Live Agent Framework -> Gateway -> Hatchet -> LangGraph retrieval canary."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from typing import Any

import app
from context_manager import context_manager


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


async def main() -> None:
    canary_id = uuid.uuid4().hex[:12]
    subject_id = f"langgraph-e2e-{canary_id}"
    chat_id = f"langgraph-e2e-chat-{canary_id}"
    parent_run_id = f"langgraph-e2e-run-{canary_id}"
    parent_task_id = f"langgraph-e2e-task-{canary_id}"
    query = f"How is the audiobrain project validated? Canary {canary_id}."

    require(
        app.langgraph_submit in app.PIPELINE_LOCAL_TOOLS,
        "langgraph_submit is not registered as an Agent Framework local tool",
    )

    async with context_manager.bind(
        f"langgraph-e2e-session-{canary_id}",
        parent_run_id,
        subject_id,
        parent_task_id,
        chat_id,
    ):
        raw_result = await app.langgraph_submit(
            "retrieval_answer",
            query,
            "audiobrain",
        )

    result: dict[str, Any] = json.loads(raw_result)
    output = result.get("output") or {}
    trace = output.get("trace") or {}
    gateway = app.TaskGatewayClient(
        os.environ.get("TASK_GATEWAY_URL", "http://127.0.0.1:8020"),
        app.load_gateway_token(),
    )
    child_trace = await gateway.trace(
        subject_id=subject_id,
        platform_task_id=str(result.get("platform_task_id") or ""),
    )
    task = child_trace.get("task") or {}
    backend = child_trace.get("backend") or {}
    structured_logs = [
        entry.get("structured") or {}
        for entry in backend.get("logs") or []
        if isinstance(entry, dict)
    ]
    completed_stages = {
        event.get("stage")
        for log in structured_logs
        if log.get("event") == "execution.completed"
        for event in log.get("timeline") or []
        if isinstance(event, dict) and event.get("status") == "completed"
    }

    require(result.get("status") == "completed", f"child did not complete: {result}")
    require(result.get("graph_name") == "retrieval_answer", "wrong graph executed")
    require(result.get("project_id") == "audiobrain", "project scope was lost")
    require(bool(result.get("platform_task_id")), "child platform task ID is missing")
    require(bool(result.get("request_id")), "child request ID is missing")
    require(output.get("checkpoint_thread_id") == result.get("request_id"), "checkpoint thread does not match child request")
    require(output.get("graph_name") == "retrieval_answer", "typed output has wrong graph")
    require(1 <= int(output.get("retrieval_rounds", 0)) <= 3, "retrieval exceeded its bounded rounds")
    require(isinstance(output.get("retrieval_evidence"), list), "retrieval evidence is not a list")
    require(isinstance(output.get("evidence_sufficient"), bool), "evidence sufficiency is not explicit")
    require(trace.get("chat_id") == chat_id, "child trace lost chat lineage")
    require(trace.get("parent_run_id") == parent_run_id, "child trace lost parent run lineage")
    require(trace.get("parent_task_id") == parent_task_id, "child trace lost parent task lineage")
    require(child_trace.get("actor_id") == "agent-framework", "Gateway actor is not Agent Framework")
    require(child_trace.get("subject_id") == subject_id, "Gateway subject ownership was lost")
    require(task.get("graph_name") == "retrieval_answer", "Gateway trace has wrong graph")
    require(
        task.get("retrieval_scopes") == [{"type": "project", "id": "audiobrain"}],
        "Gateway trace lost the typed project retrieval scope",
    )
    require(backend.get("status") == "completed", "Hatchet backend did not complete")
    require(
        "engine.langgraph.retrieval_answer" in completed_stages,
        "Hatchet logs do not prove retrieval_answer completed",
    )

    print(
        json.dumps(
            {
                "status": "passed",
                "graph_name": result["graph_name"],
                "platform_task_id": result["platform_task_id"],
                "request_id": result["request_id"],
                "checkpoint_thread_id": output["checkpoint_thread_id"],
                "retrieval_rounds": output["retrieval_rounds"],
                "evidence_count": len(output["retrieval_evidence"]),
                "evidence_sufficient": output["evidence_sufficient"],
                "lineage_verified": True,
                "tool_registered": True,
                "backend_trace_verified": True,
            },
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    asyncio.run(main())