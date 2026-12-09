"""Context budgeting and lifecycle middleware for Agent Framework runs."""

from __future__ import annotations

import inspect
import logging
import os
from contextlib import asynccontextmanager
from contextvars import ContextVar, Token
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Literal

from agent_framework import (
    ChatContext,
    ChatMiddleware,
    FunctionInvocationContext,
    FunctionMiddleware,
)

logger = logging.getLogger(__name__)

HookName = Literal[
    "before_tool_call",
    "after_tool_call",
    "before_model_call",
    "after_model_call",
]
Hook = Callable[[dict[str, Any]], Awaitable[None] | None]


class HookRegistry:
    """Register async or sync callbacks for model and tool lifecycle events."""

    def __init__(self) -> None:
        self._hooks: dict[HookName, list[Hook]] = {
            "before_tool_call": [],
            "after_tool_call": [],
            "before_model_call": [],
            "after_model_call": [],
        }

    def register(self, event: HookName, callback: Hook) -> None:
        self._hooks[event].append(callback)

    async def dispatch(self, event: HookName, payload: dict[str, Any]) -> None:
        for callback in tuple(self._hooks[event]):
            result = callback(payload)
            if inspect.isawaitable(result):
                await result


class _RunBinding:
    def __init__(
        self,
        session_id: str,
        run_id: str,
        subject_id: str | None = None,
        task_id: str | None = None,
        chat_id: str | None = None,
    ) -> None:
        self.session_id = session_id
        self.run_id = run_id
        self.subject_id = subject_id
        self.task_id = task_id
        self.chat_id = chat_id


class _LifecycleMiddleware(ChatMiddleware, FunctionMiddleware):
    def __init__(self, manager: "ContextManager") -> None:
        self._manager = manager

    async def process(self, context: ChatContext | FunctionInvocationContext, call_next: Callable[[], Awaitable[None]]) -> None:
        binding = self._manager._binding.get()
        if binding is None:
            await call_next()
            return

        if isinstance(context, FunctionInvocationContext):
            function = getattr(context, "function", None)
            name = getattr(function, "name", "unknown")
            payload = {
                "session_id": binding.session_id,
                "run_id": binding.run_id,
                "chat_id": binding.chat_id,
                "task_id": binding.task_id,
                "subject_id": binding.subject_id,
                "tool": name,
                "arguments": getattr(context, "arguments", None),
            }
            await self._manager.hooks.dispatch("before_tool_call", payload)
            try:
                await call_next()
            except BaseException as exc:
                await self._manager.hooks.dispatch(
                    "after_tool_call", {**payload, "error": str(exc), "success": False}
                )
                raise
            await self._manager.hooks.dispatch(
                "after_tool_call",
                {**payload, "result": getattr(context, "result", None), "success": True},
            )
            return

        payload = {
            "session_id": binding.session_id,
            "run_id": binding.run_id,
            "chat_id": binding.chat_id,
            "task_id": binding.task_id,
            "subject_id": binding.subject_id,
            "messages": len(getattr(context, "messages", ()) or ()),
            "stream": bool(getattr(context, "stream", False)),
        }
        await self._manager.hooks.dispatch("before_model_call", payload)
        try:
            await call_next()
        except BaseException as exc:
            await self._manager.hooks.dispatch(
                "after_model_call", {**payload, "error": str(exc), "success": False}
            )
            raise
        await self._manager.hooks.dispatch(
            "after_model_call",
            {**payload, "result": getattr(context, "result", None), "success": True},
        )


class ContextManager:
    """Track approximate context usage, compact old turns, and expose hooks."""

    def __init__(
        self,
        *,
        threshold_tokens: int | None = None,
        keep_recent_messages: int = 8,
    ) -> None:
        self.threshold_tokens = threshold_tokens or int(
            os.environ.get("CONTEXT_COMPACTION_THRESHOLD_TOKENS", "98304")
        )
        self.keep_recent_messages = keep_recent_messages
        self.hooks = HookRegistry()
        self._binding: ContextVar[_RunBinding | None] = ContextVar(
            "agent_context_binding", default=None
        )
        self.middleware = _LifecycleMiddleware(self)
        self._usage_by_session: dict[str, int] = {}

    @asynccontextmanager
    async def bind(
        self,
        session_id: str,
        run_id: str,
        subject_id: str | None = None,
        task_id: str | None = None,
        chat_id: str | None = None,
    ):
        token: Token[_RunBinding | None] = self._binding.set(
            _RunBinding(
                session_id=session_id,
                run_id=run_id,
                subject_id=subject_id,
                task_id=task_id,
                chat_id=chat_id,
            )
        )
        try:
            yield
        finally:
            self._binding.reset(token)

    @staticmethod
    def _messages(session: Any) -> list[Any]:
        state = getattr(session, "state", {})
        in_memory = state.get("in_memory", {}) if isinstance(state, dict) else {}
        messages = in_memory.get("messages", []) if isinstance(in_memory, dict) else []
        return messages if isinstance(messages, list) else []

    @staticmethod
    def _content(message: Any) -> str:
        if isinstance(message, dict):
            content = message.get("content", message.get("text", ""))
        else:
            content = getattr(message, "text", None)
            if content is None:
                content = getattr(message, "contents", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return " ".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content
            )
        return str(content)

    @classmethod
    def estimate_tokens(cls, messages: list[Any]) -> int:
        return max(1, sum(len(cls._content(message)) for message in messages) // 4)

    def usage(self, session_id: str) -> int:
        return self._usage_by_session.get(session_id, 0)

    def current_session_id(self) -> str | None:
        """The session_id bound to the current run, or None outside a run.

        Lets tool functions attribute work to the active session without the
        shared (cached, cross-session) agent needing per-session construction.
        """
        binding = self._binding.get()
        return binding.session_id if binding is not None else None

    def current_run_id(self) -> str | None:
        binding = self._binding.get()
        return binding.run_id if binding is not None else None

    def current_subject_id(self) -> str | None:
        binding = self._binding.get()
        return binding.subject_id if binding is not None else None

    def current_task_id(self) -> str | None:
        binding = self._binding.get()
        return binding.task_id if binding is not None else None

    def current_chat_id(self) -> str | None:
        binding = self._binding.get()
        return binding.chat_id if binding is not None else None

    def prepare_session(
        self,
        session_id: str,
        session: Any,
        *,
        context_window_tokens: int | None = None,
    ) -> int:
        """Compact old messages when the estimated prompt reaches its budget."""
        messages = self._messages(session)
        tokens = self.estimate_tokens(messages)
        self._usage_by_session[session_id] = tokens
        state = session.state
        threshold = self.threshold_tokens
        if context_window_tokens is not None:
            threshold = min(threshold, int(context_window_tokens * 0.75))
        manager_state = state.setdefault("context_manager", {})
        manager_state["estimated_tokens"] = tokens
        manager_state["threshold_tokens"] = threshold
        if tokens <= threshold or len(messages) <= self.keep_recent_messages:
            return tokens

        split_at = len(messages) - self.keep_recent_messages
        older, recent = messages[:split_at], messages[split_at:]
        archived = state.setdefault("archived_messages", [])
        archived.extend(older)
        previous_summary = manager_state.get("summary", "")
        snippets = [
            f"{getattr(item, 'role', item.get('role', 'message') if isinstance(item, dict) else 'message')}: "
            f"{self._content(item)[:60]}"
            for item in older[-6:]
        ]
        summary_parts = [part for part in (previous_summary[:240], *snippets) if part]
        summary = (
            f"Earlier context from {len(older)} archived messages:\n"
            + "\n".join(summary_parts)
        )
        summary_message = {"role": "system", "content": summary, "metadata": {"compacted": True}}
        state.setdefault("in_memory", {})["messages"] = [summary_message, *recent]
        manager_state["summary"] = summary
        manager_state["compactions"] = manager_state.get("compactions", 0) + 1
        tokens = self.estimate_tokens([summary_message, *recent])
        manager_state["estimated_tokens"] = tokens
        self._usage_by_session[session_id] = tokens
        logger.info(
            "session context compacted",
            extra={
                "fields": {
                    "session_id": session_id,
                    "tokens_before": self.estimate_tokens(messages),
                    "tokens_after": tokens,
                    "messages_archived": len(older),
                }
            },
        )
        return tokens

    def reset_context(self, session: Any, session_id: str | None = None) -> int:
        """Archive active context while retaining the durable session history."""
        state = session.state
        messages = self._messages(session)
        archived = state.setdefault("archived_messages", [])
        archived.extend(messages)
        stage_contexts = state.get("_pipeline_stage_contexts", {})
        archived_count = len(messages)
        if isinstance(stage_contexts, dict):
            for stage, stage_state in stage_contexts.items():
                if not isinstance(stage_state, dict):
                    continue
                stage_archived = stage_state.get("archived_messages", [])
                if isinstance(stage_archived, list):
                    archived.extend(stage_archived)
                    archived_count += len(stage_archived)
                stage_messages = self._messages(SimpleNamespace(state=stage_state))
                archived.extend(stage_messages)
                archived_count += len(stage_messages)
                if session_id is not None:
                    self._usage_by_session.pop(f"{session_id}:{stage}", None)
        manager_state = state.get("context_manager", {})
        manager_state.pop("summary", None)
        manager_state["estimated_tokens"] = 0
        manager_state["compactions"] = manager_state.get("compactions", 0)
        state.clear()
        state.update(
            archived_messages=archived,
            context_manager=manager_state,
            in_memory={"messages": []},
        )
        if session_id is not None:
            self._usage_by_session[session_id] = 0
        return archived_count


context_manager = ContextManager()
