from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from task_platform.observability import ExecutionTrace


class GraphName(StrEnum):
    NORMALIZE_TEXT = "normalize_text"
    RETRIEVAL_ANSWER = "retrieval_answer"


class RetrievalScope(BaseModel):
    type: Literal["project", "session", "task", "user"]
    id: str = Field(min_length=1, max_length=512)


class RetrievalEvidence(BaseModel):
    memory_id: int
    content: str = Field(max_length=20_000)
    memory_type: str = "note"
    scope_type: str = ""
    scope_id: str = ""
    source_uri: str = ""
    source_revision: str = ""
    similarity: float = 0.0
    confidence: float = 1.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class SmokeTaskInput(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=20_000)
    # Human-readable label for this run, surfaced as the Hatchet display_name
    # (via additional_metadata["name"]) so a person scanning the Hatchet UI sees
    # the agent / objective / step -- e.g. "play-platform: step 2 add manifest"
    # -- instead of the static service workflow name "core-services-smoke-v1".
    display_name: str | None = Field(default=None, max_length=256)
    workflow: Literal["agent_v1", "langgraph_v1", "normalize_v1"] = "normalize_v1"
    graph_name: GraphName | None = None
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    subject_id: str | None = Field(default=None, min_length=1, max_length=128)
    model: str | None = Field(default=None, max_length=256)
    chat_id: str | None = Field(default=None, min_length=1, max_length=128)
    parent_run_id: str | None = Field(default=None, min_length=1, max_length=128)
    parent_task_id: str | None = Field(default=None, min_length=1, max_length=128)
    engine: Literal["direct", "langgraph"] = "direct"
    failure_mode: Literal["connection", "none", "policy", "timeout"] = "none"
    delay_seconds: float = Field(default=0, ge=0, le=60)
    retrieval_scopes: list[RetrievalScope] = Field(default_factory=list, max_length=20)
    retrieval_memory_types: list[str] = Field(default_factory=list, max_length=20)
    retrieval_current_revision: str = Field(default="", max_length=128)
    retrieval_limit: int = Field(default=8, ge=1, le=20)
    retrieval_max_rounds: int = Field(default=3, ge=1, le=3)
    retrieval_min_similarity: float = Field(default=0.35, ge=-1.0, le=1.0)
    retrieval_max_age_days: int = Field(default=30, ge=1, le=3650)

    @model_validator(mode="after")
    def validate_workflow_fields(self) -> "SmokeTaskInput":
        if self.workflow == "agent_v1" and (
            self.session_id is None or self.subject_id is None
        ):
            raise ValueError("agent_v1 requires session_id and subject_id")
        if self.workflow == "langgraph_v1" and (
            self.graph_name is None
            or self.subject_id is None
            or self.chat_id is None
            or self.parent_run_id is None
            or self.parent_task_id is None
        ):
            raise ValueError(
                "langgraph_v1 requires graph_name, subject_id, chat_id, "
                "parent_run_id, and parent_task_id"
            )
        if self.graph_name == GraphName.RETRIEVAL_ANSWER and not self.retrieval_scopes:
            raise ValueError("retrieval_answer requires at least one retrieval scope")
        return self


class SmokeTaskOutput(BaseModel):
    request_id: str
    workflow: Literal["agent_v1", "langgraph_v1", "normalize_v1"] = "normalize_v1"
    graph_name: str | None = None
    normalized_message: str = ""
    engine: Literal["agent-framework", "direct", "langgraph"]
    checkpoint_thread_id: str | None = None
    agent_task_id: str | None = None
    agent_status: str | None = None
    verdict: str | None = None
    verdict_summary: str | None = None
    response: str = ""
    retrieval_evidence: list[RetrievalEvidence] = Field(default_factory=list)
    retrieval_queries: list[str] = Field(default_factory=list)
    retrieval_rounds: int = 0
    evidence_sufficient: bool | None = None
    evidence_gaps: list[str] = Field(default_factory=list)
    trace: ExecutionTrace
