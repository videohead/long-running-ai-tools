from typing import Literal

from pydantic import BaseModel, Field, model_validator

from task_platform.observability import ExecutionTrace


class SmokeTaskInput(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=4096)
    workflow: Literal["agent_v1", "langgraph_v1", "normalize_v1"] = "normalize_v1"
    graph_name: Literal["normalize_text"] | None = None
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    subject_id: str | None = Field(default=None, min_length=1, max_length=128)
    model: str | None = Field(default=None, max_length=256)
    chat_id: str | None = Field(default=None, min_length=1, max_length=128)
    parent_run_id: str | None = Field(default=None, min_length=1, max_length=128)
    parent_task_id: str | None = Field(default=None, min_length=1, max_length=128)
    engine: Literal["direct", "langgraph"] = "direct"
    failure_mode: Literal["connection", "none", "policy", "timeout"] = "none"
    delay_seconds: float = Field(default=0, ge=0, le=60)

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
    trace: ExecutionTrace
