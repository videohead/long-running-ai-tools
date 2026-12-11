import pytest

from task_platform.engines.retrieval_answer import (
    assess,
    build_retrieval_graph,
    rerank,
)


def retrieval_state(**overrides):
    state = {
        "query": "How is the project validated?",
        "subject_id": "user-a",
        "session_id": "chat-a",
        "scopes": [{"type": "project", "id": "audiobrain"}],
        "memory_types": [],
        "current_revision": "",
        "limit": 8,
        "max_rounds": 3,
        "min_similarity": 0.35,
        "max_age_days": 30,
        "round": 0,
        "queries": [],
        "candidates": [],
        "evidence": [],
        "sufficient": False,
        "gaps": [],
    }
    state.update(overrides)
    return state


class FakeMemoryClient:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = 0

    async def query(self, state):
        self.calls += 1
        return next(self.responses)

    @staticmethod
    def refined_query(state):
        return f"{state['query']} Evidence gaps: {'; '.join(state['gaps'])}"


def test_rerank_deduplicates_by_memory_id_and_combined_score() -> None:
    result = rerank(
        retrieval_state(
            limit=2,
            candidates=[
                {"memory_id": 1, "content": "weak", "similarity": 0.8, "confidence": 0.5},
                {"memory_id": 1, "content": "strong", "similarity": 0.7, "confidence": 0.9},
                {"memory_id": 2, "content": "second", "similarity": 0.6, "confidence": 0.8},
                {"memory_id": "invalid", "content": "ignored", "similarity": 1.0},
            ],
        )
    )

    assert [item["content"] for item in result["evidence"]] == ["strong", "second"]


def test_assess_reports_gaps_and_accepts_independent_sources() -> None:
    empty = assess(retrieval_state())
    assert empty == {
        "gaps": ["No scoped evidence was retrieved."],
        "sufficient": False,
    }

    corroborated = assess(
        retrieval_state(
            evidence=[
                {"memory_id": 1, "source_uri": "doc-a", "similarity": 0.5},
                {"memory_id": 2, "source_uri": "doc-b", "similarity": 0.45},
            ]
        )
    )
    assert corroborated["sufficient"] is True
    assert corroborated["gaps"] == ["No high-similarity evidence was retrieved."]


@pytest.mark.asyncio
async def test_graph_stops_after_bounded_refinement_rounds() -> None:
    client = FakeMemoryClient([[], [], []])
    graph = build_retrieval_graph(client).compile()

    result = await graph.ainvoke(retrieval_state(max_rounds=3))

    assert result["round"] == 3
    assert client.calls == 3
    assert result["sufficient"] is False
    assert len(result["queries"]) == 3
    assert "Evidence gaps:" in result["queries"][1]


@pytest.mark.asyncio
async def test_graph_stops_early_for_high_similarity_evidence() -> None:
    client = FakeMemoryClient(
        [[{"memory_id": 1, "content": "answer", "similarity": 0.92}]]
    )
    graph = build_retrieval_graph(client).compile()

    result = await graph.ainvoke(retrieval_state())

    assert result["round"] == 1
    assert client.calls == 1
    assert result["sufficient"] is True