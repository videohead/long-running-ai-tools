"""Bounded, checkpointed retrieval graph for evidence collection."""

from __future__ import annotations

import json
import os
from typing import Any, TypedDict
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph

from task_platform.contracts import (
    RetrievalEvidence,
    SmokeTaskInput,
    SmokeTaskOutput,
)
from task_platform.observability import TimelineRecorder


class RetrievalAnswerState(TypedDict):
    query: str
    subject_id: str
    session_id: str
    scopes: list[dict[str, str]]
    memory_types: list[str]
    current_revision: str
    limit: int
    max_rounds: int
    min_similarity: float
    max_age_days: int
    round: int
    queries: list[str]
    candidates: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    sufficient: bool
    gaps: list[str]


class MemoryRetrievalClient:
    def __init__(
        self,
        base_url: str | None = None,
        timeout_seconds: float = 15,
    ) -> None:
        self.base_url = (
            base_url
            or os.environ.get("MEMORY_SERVICE_URL", "http://127.0.0.1:8003")
        ).rstrip("/")
        self.timeout_seconds = timeout_seconds

    async def query(self, state: RetrievalAnswerState) -> list[dict[str, Any]]:
        query = state["query"] if state["round"] == 0 else self.refined_query(state)
        payload = {
            "session_id": state["session_id"],
            "subject_id": state["subject_id"],
            "query": query[:4000],
            "limit": state["limit"],
            "scopes": state["scopes"],
            "memory_types": state["memory_types"],
            "current_revision": state["current_revision"],
            "include_revisioned_without_current": False,
            "max_age_days": state["max_age_days"],
            "min_similarity": state["min_similarity"],
        }

        def send() -> list[dict[str, Any]]:
            request = Request(
                f"{self.base_url}/memory/query",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    body = json.load(response)
            except (HTTPError, URLError, TimeoutError, OSError) as error:
                raise ConnectionError("Memory retrieval service is unavailable") from error
            memories = body.get("memories") if isinstance(body, dict) else None
            if not isinstance(memories, list):
                raise RuntimeError("Memory retrieval returned an invalid response")
            return [item for item in memories if isinstance(item, dict)]

        import asyncio

        return await asyncio.to_thread(send)

    @staticmethod
    def refined_query(state: RetrievalAnswerState) -> str:
        gaps = "; ".join(state["gaps"]) or "additional corroborating evidence"
        return f"{state['query']} Evidence gaps: {gaps}"


def retrieve_node(client: MemoryRetrievalClient):
    async def retrieve(state: RetrievalAnswerState) -> dict[str, Any]:
        query = state["query"] if state["round"] == 0 else client.refined_query(state)
        candidates = await client.query(state)
        return {
            "candidates": [*state["candidates"], *candidates],
            "queries": [*state["queries"], query],
            "round": state["round"] + 1,
        }

    return retrieve


def rerank(state: RetrievalAnswerState) -> dict[str, Any]:
    best_by_id: dict[int, dict[str, Any]] = {}
    for candidate in state["candidates"]:
        try:
            memory_id = int(candidate.get("memory_id"))
        except (TypeError, ValueError):
            continue
        current = best_by_id.get(memory_id)
        score = float(candidate.get("similarity") or 0.0) * float(
            candidate.get("confidence") or 1.0
        )
        current_score = (
            float(current.get("similarity") or 0.0)
            * float(current.get("confidence") or 1.0)
            if current
            else -1.0
        )
        if current is None or score > current_score:
            best_by_id[memory_id] = candidate
    evidence = sorted(
        best_by_id.values(),
        key=lambda item: (
            float(item.get("similarity") or 0.0)
            * float(item.get("confidence") or 1.0)
        ),
        reverse=True,
    )[: state["limit"]]
    return {"evidence": evidence}


def assess(state: RetrievalAnswerState) -> dict[str, Any]:
    evidence = state["evidence"]
    source_count = len(
        {
            str(item.get("source_uri") or item.get("memory_id"))
            for item in evidence
        }
    )
    top_similarity = max(
        (float(item.get("similarity") or 0.0) for item in evidence),
        default=0.0,
    )
    sufficient = bool(evidence) and (
        source_count >= 2 or top_similarity >= max(0.7, state["min_similarity"])
    )
    gaps: list[str] = []
    if not evidence:
        gaps.append("No scoped evidence was retrieved.")
    elif source_count < 2:
        gaps.append("Only one independent source was retrieved.")
    if evidence and top_similarity < max(0.7, state["min_similarity"]):
        gaps.append("No high-similarity evidence was retrieved.")
    return {"gaps": gaps, "sufficient": sufficient}


def route_after_assessment(state: RetrievalAnswerState) -> str:
    if state["sufficient"] or state["round"] >= state["max_rounds"]:
        return "finish"
    return "retrieve"


def build_retrieval_graph(client: MemoryRetrievalClient):
    builder = StateGraph(RetrievalAnswerState)
    builder.add_node("retrieve", retrieve_node(client))
    builder.add_node("rerank", rerank)
    builder.add_node("assess", assess)
    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "rerank")
    builder.add_edge("rerank", "assess")
    builder.add_conditional_edges(
        "assess",
        route_after_assessment,
        {"finish": END, "retrieve": "retrieve"},
    )
    return builder


class RetrievalAnswerEngine:
    def __init__(
        self,
        database_url: str | None = None,
        client: MemoryRetrievalClient | None = None,
    ) -> None:
        self.database_url = database_url or os.environ["CHECKPOINT_DATABASE_URL"]
        self.client = client or MemoryRetrievalClient()

    async def execute(self, request: SmokeTaskInput) -> SmokeTaskOutput:
        timeline = TimelineRecorder(request.request_id)
        started_at = timeline.started("engine.langgraph.retrieval_answer")
        initial: RetrievalAnswerState = {
            "query": request.message,
            "subject_id": request.subject_id or "",
            "session_id": request.session_id or request.chat_id or request.request_id,
            "scopes": [scope.model_dump() for scope in request.retrieval_scopes],
            "memory_types": list(request.retrieval_memory_types),
            "current_revision": request.retrieval_current_revision,
            "limit": request.retrieval_limit,
            "max_rounds": request.retrieval_max_rounds,
            "min_similarity": request.retrieval_min_similarity,
            "max_age_days": request.retrieval_max_age_days,
            "round": 0,
            "queries": [],
            "candidates": [],
            "evidence": [],
            "sufficient": False,
            "gaps": [],
        }
        config = {"configurable": {"thread_id": request.request_id}}
        async with AsyncPostgresSaver.from_conn_string(self.database_url) as checkpointer:
            graph = build_retrieval_graph(self.client).compile(checkpointer=checkpointer)
            result = await graph.ainvoke(initial, config)
        timeline.finished(
            "engine.langgraph.retrieval_answer",
            started_at,
            detail=f"rounds={result['round']} evidence={len(result['evidence'])}",
        )
        trace = timeline.trace()
        trace.chat_id = request.chat_id
        trace.parent_run_id = request.parent_run_id
        trace.parent_task_id = request.parent_task_id
        evidence = [RetrievalEvidence.model_validate(item) for item in result["evidence"]]
        response = (
            "Evidence package is sufficient for synthesis."
            if result["sufficient"]
            else "Evidence package is incomplete; review evidence_gaps before synthesis."
        )
        return SmokeTaskOutput(
            request_id=request.request_id,
            workflow=request.workflow,
            graph_name=request.graph_name,
            engine="langgraph",
            checkpoint_thread_id=request.request_id,
            response=response,
            retrieval_evidence=evidence,
            retrieval_queries=result["queries"],
            retrieval_rounds=result["round"],
            evidence_sufficient=result["sufficient"],
            evidence_gaps=result["gaps"],
            trace=trace,
        )
