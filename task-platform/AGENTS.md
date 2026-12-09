# Task Platform Instructions

- Keep Hatchet task state, LangGraph checkpoints, and evaluator state separate.
- Keep Hatchet SDK types inside `task_platform.hatchet_app`.
- Keep LangGraph types inside `task_platform.engines.langgraph`.
- Domain contracts must remain JSON-compatible Pydantic models.
- Initial workflows are deterministic and read-only.
- Never add host mounts, the Docker socket, or mutation-capable MCP tools.
- Validate direct execution before adding graph behavior.
