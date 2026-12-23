"""Context budgeting and lifecycle middleware for Agent Framework runs."""

from __future__ import annotations

import inspect
import copy
import json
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


def _message_role(message: Any) -> str:
    if isinstance(message, dict):
        return str(message.get("role", ""))
    return str(getattr(message, "role", "") or "")


def _message_text(message: Any) -> str:
    """Best-effort text of a message's user-visible content."""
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
            str(part.get("text", "") if isinstance(part, dict) else part)
            for part in content
        )
    return str(content or "")


def _is_genuine_user_message(message: Any) -> bool:
    """True for a user-role message that is real user input.

    Tool results that the harness re-injects as user-role messages wrapped in
    <tool_response>...</tool_response> do NOT count: chat templates that scan
    for "the last genuine user query" (e.g. the Qwen4 basalt runner) treat
    those as non-queries and reject a conversation containing nothing else.
    """
    if _message_role(message) != "user":
        return False
    text = _message_text(message).strip()
    return not (text.startswith("<tool_response>") and text.endswith("</tool_response>"))


def _has_genuine_user_message(messages: list[Any]) -> bool:
    return any(_is_genuine_user_message(message) for message in messages)


def _with_continuation_user_message(messages: list[Any]) -> list[Any]:
    """Append a minimal user turn so the request stays template-valid.

    Used only as a last resort: when compaction (or an unusual incoming
    shape) would leave a model call with no genuine user message, models
    whose chat template requires one reject it outright. The tool results in
    the conversation still carry the real context; this turn just tells the
    model to continue from where the tool output left off.
    """
    from agent_framework import Message

    continuation = Message(
        role="user",
        contents=[
            "Continue from the tool results above: complete the current step "
            "using the information already gathered."
        ],
    )
    return [*messages, continuation]

HookName = Literal[
    "before_tool_call",
    "after_tool_call",
    "before_model_call",
    "after_model_call",
]
Hook = Callable[[dict[str, Any]], Awaitable[None] | None]


import re as _re

# The Qwen4/Hermes tool-call format leaks its XML parameter markup into argument
# VALUES: a value arrives as "realvalue\n</parameter>\n<parameter=name>\nrealvalue"
# (the value duplicated around the tags). This produced live failures like a
# working_dir of "/opt/dev-projects/play-platform\n</parameter>\n<parameter=...".
# Strip the tags and collapse the duplication so the tool gets the clean value.
_XML_PARAM_TAG = _re.compile(r"</?parameter\s*=\s*[^>]+>|</?parameter>")


def _sanitize_arg_value(value: Any) -> Any:
    """Clean a single tool-call argument value of leaked Hermes/XML parameter tags."""
    if not isinstance(value, str) or "<parameter" not in value and "</parameter" not in value:
        return value
    # Remove the tag lines entirely, then drop empty lines the removal leaves.
    lines = [ln for ln in _XML_PARAM_TAG.sub("", value).splitlines() if ln.strip()]
    if not lines:
        return value
    # The leaked form duplicates the real value around the tags; after stripping,
    # the same line may repeat. Collapse consecutive duplicates and, if every
    # remaining line is identical, return just one.
    deduped: list[str] = []
    for ln in lines:
        if not deduped or deduped[-1] != ln:
            deduped.append(ln)
    if deduped and all(ln == deduped[0] for ln in deduped):
        return deduped[0]
    return "\n".join(deduped)


def sanitize_tool_arguments(arguments: Any) -> tuple[Any, bool]:
    """Sanitize a tool-call arguments mapping of leaked XML parameter tags.

    Returns (cleaned_arguments, changed). Only touches string values; a dict is
    cleaned per-key, anything else passes through unchanged.
    """
    if not isinstance(arguments, dict):
        return arguments, False
    changed = False
    cleaned: dict[str, Any] = {}
    for key, val in arguments.items():
        new_val = _sanitize_arg_value(val)
        if new_val != val:
            changed = True
        cleaned[key] = new_val
    return cleaned, changed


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

    def unregister(self, event: HookName, callback: Hook) -> None:
        """Remove a previously registered callback (no-op if absent).

        Needed by callers that register a per-step hook (e.g. the task
        runner's stall-detection tool-activity clock) and must remove it when
        the step ends so repeated steps don't stack duplicate callbacks on
        the shared, process-wide registry.
        """
        try:
            self._hooks[event].remove(callback)
        except ValueError:
            pass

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
        context_window_tokens: int | None = None,
        max_output_tokens: int | None = None,
    ) -> None:
        self.session_id = session_id
        self.run_id = run_id
        self.subject_id = subject_id
        self.task_id = task_id
        self.chat_id = chat_id
        self.context_window_tokens = context_window_tokens
        self.max_output_tokens = max_output_tokens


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
            # Sanitize leaked XML parameter tags in the model's argument values
            # BEFORE the tool runs, so a malformed Qwen4/Hermes tool call does
            # not reach the tool with a garbage value (e.g. a working_dir with
            # embedded </parameter> markup). Cleaned args are written back onto
            # the context so the tool sees the repaired value.
            raw_args = getattr(context, "arguments", None)
            cleaned_args, args_changed = sanitize_tool_arguments(raw_args)
            if args_changed:
                try:
                    setattr(context, "arguments", cleaned_args)
                    logger.warning(
                        "sanitized malformed tool-call arguments for %s (stripped leaked XML parameter markup)",
                        name,
                    )
                except Exception:  # noqa: BLE001 - never block a tool call on sanitation
                    cleaned_args = raw_args
            payload = {
                "session_id": binding.session_id,
                "run_id": binding.run_id,
                "chat_id": binding.chat_id,
                "task_id": binding.task_id,
                "subject_id": binding.subject_id,
                "tool": name,
                "arguments": cleaned_args,
                "arguments_sanitized": args_changed,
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
        compacted = self._manager.compact_chat_context(context)
        payload.update(
            estimated_input_tokens=compacted["tokens_after"],
            compaction_removed_messages=compacted["messages_removed"],
        )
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
            # Default lowered 98304 -> 24576. The harness was observed sending
            # ~100k-token prompts (runner prompt_tokens: 103499), so the reasoning
            # model spent the whole step budget in PREFILL reading the accumulated
            # context instead of generating (the 600s step-1 timeout, 2026-12-21).
            # A tight working budget forces truncation+compaction every call so the
            # model GENERATES (like Copilot's incremental context) rather than
            # re-reading a giant history blob. Retrieved content belongs in the
            # vector store, recalled on demand -- not accumulated in-context.
            os.environ.get("CONTEXT_COMPACTION_THRESHOLD_TOKENS", "24576")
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
        context_window_tokens: int | None = None,
        max_output_tokens: int | None = None,
    ):
        token: Token[_RunBinding | None] = self._binding.set(
            _RunBinding(
                session_id=session_id,
                run_id=run_id,
                subject_id=subject_id,
                task_id=task_id,
                chat_id=chat_id,
                context_window_tokens=context_window_tokens,
                max_output_tokens=max_output_tokens,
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
        def serialized(message: Any) -> str:
            to_dict = getattr(message, "to_dict", None)
            if callable(to_dict):
                try:
                    return json.dumps(to_dict(), ensure_ascii=False, default=str)
                except (TypeError, ValueError):
                    pass
            try:
                return json.dumps(message, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                return cls._content(message)

        return max(1, sum(len(serialized(message)) for message in messages) // 4)

    @classmethod
    def _truncate_longest_string(
        cls, value: Any, *, needed_chars: int, protected_keys: set[str]
    ) -> tuple[Any, int]:
        if isinstance(value, dict):
            removed = 0
            for key, item in value.items():
                if key in protected_keys:
                    continue
                replacement, count = cls._truncate_longest_string(
                    item, needed_chars=max(0, needed_chars - removed), protected_keys=protected_keys
                )
                value[key] = replacement
                removed += count
                if removed >= needed_chars:
                    break
            return value, removed
        if isinstance(value, list):
            removed = 0
            for index, item in enumerate(value):
                replacement, count = cls._truncate_longest_string(
                    item, needed_chars=max(0, needed_chars - removed), protected_keys=protected_keys
                )
                value[index] = replacement
                removed += count
                if removed >= needed_chars:
                    break
            return value, removed
        if isinstance(value, str) and needed_chars > 0 and len(value) > 1024:
            marker = "\n[… context compacted …]\n"
            removable = max(0, len(value) - 1024 - len(marker))
            remove = min(removable, needed_chars)
            if remove > 0:
                head = max(512, (len(value) - remove - len(marker)) // 2)
                tail = max(0, len(value) - remove - len(marker) - head)
                return value[:head] + marker + value[-tail:] if tail else value[:head] + marker, remove
        return value, 0

    def compact_chat_context(self, context: ChatContext) -> dict[str, int]:
        """Trim a live request before provider serialization.

        This handles tool output and in-flight harness history, which session
        compaction cannot see until after a model call has completed.
        """
        messages = copy.deepcopy(list(getattr(context, "messages", ()) or ()))
        tokens_before = self.estimate_tokens(messages)
        binding = self._binding.get()
        context_window = (
            binding.context_window_tokens
            if binding and binding.context_window_tokens
            else int(os.environ.get("HARNESS_CONTEXT_WINDOW_TOKENS", "65536"))
        )
        max_output = (
            binding.max_output_tokens
            if binding and binding.max_output_tokens
            else int(os.environ.get("HARNESS_MAX_OUTPUT_TOKENS", "2048"))
        )
        try:
            options_text = json.dumps(
                getattr(context, "options", None), ensure_ascii=False, default=str
            )
        except (TypeError, ValueError):
            options_text = ""
        options_tokens = len(options_text) // 4
        target = max(
            512,
            min(self.threshold_tokens, int((context_window - max_output) * 0.75) - options_tokens),
        )
        if tokens_before <= target:
            context.messages = messages
            return {
                "tokens_before": tokens_before,
                "tokens_after": tokens_before,
                "messages_removed": 0,
            }

        original_count = len(messages)
        system_messages = [message for message in messages if getattr(message, "role", None) == "system"]
        request_messages = [message for message in messages if getattr(message, "role", None) != "system"]
        # Shrink oversized payloads (tool results, long assistant turns) BEFORE
        # dropping any messages, so a large tool result is truncated rather
        # than discarded. Truncation protects the keys that carry structure
        # (role/type/call_id/name/id), never the message list itself.
        compacted_messages = system_messages + request_messages
        over = self.estimate_tokens(compacted_messages) - target
        if over > 0:
            payloads = [
                message.to_dict() if callable(getattr(message, "to_dict", None)) else message
                for message in compacted_messages
            ]
            # Undershoot slightly: estimate_tokens is a rough chars/4 heuristic,
            # so truncating to exactly `over` can land a token or two above the
            # target, and the drop pass below would then discard a message that
            # truncation had already shrunk. A small margin keeps the truncated
            # payload instead.
            needed_chars = int(over * 4 * 1.05) + 64
            self._truncate_longest_string(
                payloads,
                needed_chars=needed_chars,
                protected_keys={"type", "role", "message_id", "call_id", "name", "id"},
            )
            from agent_framework import Message

            compacted_messages = [
                Message.from_dict(payload) if isinstance(payload, dict) else payload
                for payload in payloads
            ]
            # Re-slice the working lists from the truncated result: the drop
            # pass below must estimate what truncation actually produced, not
            # the oversized pre-truncation payloads.
            system_messages = [
                message
                for message in compacted_messages
                if getattr(message, "role", None) == "system"
            ]
            request_messages = [
                message
                for message in compacted_messages
                if getattr(message, "role", None) != "system"
            ]

        # Only if truncation alone cannot reach the target, drop messages --
        # and never a genuine user turn. Compaction used to pop from the
        # front, which removed the original user prompt first; a conversation
        # left with only assistant/tool turns has no genuine user message, and
        # chat templates that require a user query (the Qwen4 basalt runner
        # raises "No user query found in messages." when every user turn is a
        # <tool_response> block) reject the request with a 400. Observed live
        # on long tool-heavy runs whose prompt crossed the compaction threshold
        # mid-tool-loop.
        while (
            request_messages
            and self.estimate_tokens(system_messages + request_messages) > target
        ):
            if len(request_messages) == 1:
                break
            droppable = [
                message
                for message in request_messages
                if not _is_genuine_user_message(message)
            ]
            if not droppable:
                # Every remaining message is a genuine user turn; trimming
                # further would remove the prompt the model is answering.
                break
            # Drop the oldest non-genuine-user message.
            for index, message in enumerate(request_messages):
                if not _is_genuine_user_message(message):
                    request_messages.pop(index)
                    break
            compacted_messages = system_messages + request_messages

        if not _has_genuine_user_message(compacted_messages):
            compacted_messages = _with_continuation_user_message(compacted_messages)

        context.messages = compacted_messages
        tokens_after = self.estimate_tokens(compacted_messages)
        logger.info(
            "live model context compacted",
            extra={
                "fields": {
                    "tokens_before": tokens_before,
                    "tokens_after": tokens_after,
                    "token_target": target,
                    "messages_removed": max(0, original_count - len(compacted_messages)),
                }
            },
        )
        return {
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
            "messages_removed": max(0, original_count - len(compacted_messages)),
        }

    def usage(self, session_id: str) -> int:
        return self._usage_by_session.get(session_id, 0)

    def compact_text(
        self,
        text: str,
        *,
        context_window_tokens: int,
        max_output_tokens: int,
    ) -> str:
        """Bound one new stage input while preserving its head and tail.

        Stage entry prompts may themselves be larger than the model window
        before they ever become session history. Compacting them here keeps
        every agent/provider path safe; the live chat middleware separately
        handles tool results created during an agent loop.
        """
        token_budget = min(
            self.threshold_tokens,
            max(512, int((context_window_tokens - max_output_tokens) * 0.6)),
        )
        char_budget = token_budget * 4
        if len(text) <= char_budget:
            return text
        marker = "\n\n[… request compacted to fit the model context …]\n\n"
        retained = max(0, char_budget - len(marker))
        head = retained // 2
        tail = retained - head
        compacted = text[:head] + marker + (text[-tail:] if tail else "")
        logger.info(
            "stage input compacted",
            extra={
                "fields": {
                    "chars_before": len(text),
                    "chars_after": len(compacted),
                    "token_budget": token_budget,
                    "context_window_tokens": context_window_tokens,
                }
            },
        )
        return compacted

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
