import asyncio
import json
import os
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from agent_framework import AgentSession, BaseChatClient, ChatResponse, Message, TodoItem, TodoProvider
from agent_framework._types import Content
from agent_framework.openai import OpenAIChatCompletionClient
from context_manager import ContextManager, HookRegistry
from memory_client import MAX_MEMORY_QUERY_CHARS, MemoryServiceClient
from memory_service import (
    EMBEDDING_DIMENSIONS,
    QUERY_INSTRUCTION,
    _embed_sync,
    _vector_literal,
    app as memory_app,
)
from pipeline import (
    EVALUATOR_CONFIG,
    GENERATOR_CONFIG,
    INVOCATION_LIMIT_FALLBACK_TEXT,
    PLANNER_CONFIG,
    PipelineResult,
    _extract_text_and_tool_results,
    _get_stage_session,
    _save_stage_session,
    apply_truncated_tool_call_repair,
    build_stage_agent,
    parse_plan,
    run_pipeline,
    run_planner_stage,
    sanitize_truncated_tool_calls,
)
from session_service import METADATA_KEY
from session_store_client import RemoteSessionStore, SessionStoreError
import session_service


class ContextManagerTests(unittest.TestCase):
    def test_compaction_archives_history_and_reset_preserves_it(self):
        manager = ContextManager(threshold_tokens=20, keep_recent_messages=2)
        session = SimpleNamespace(
            state={
                "in_memory": {
                    "messages": [
                        {"role": "user", "content": "first " * 20},
                        {"role": "assistant", "content": "second " * 20},
                        {"role": "user", "content": "third " * 20},
                        {"role": "assistant", "content": "fourth " * 20},
                    ]
                },
                "todo_provider": {"tasks": ["stale task"]},
            }
        )

        original_tokens = manager.estimate_tokens(session.state["in_memory"]["messages"])
        manager.prepare_session("session-a", session)

        self.assertEqual(len(session.state["archived_messages"]), 2)
        self.assertEqual(len(session.state["in_memory"]["messages"]), 3)
        self.assertTrue(session.state["in_memory"]["messages"][0]["metadata"]["compacted"])
        self.assertLess(manager.usage("session-a"), original_tokens)

        archived_count = manager.reset_context(session, "session-a")
        self.assertEqual(archived_count, 3)
        self.assertEqual(session.state["in_memory"]["messages"], [])
        self.assertEqual(len(session.state["archived_messages"]), 5)
        self.assertEqual(manager.usage("session-a"), 0)
        self.assertNotIn("todo_provider", session.state)

    def test_pipeline_stages_keep_separate_contexts(self):
        parent = AgentSession(session_id="session-a")
        parent.state["in_memory"] = {
            "messages": [{"role": "user", "content": "previous request"}]
        }

        planner = _get_stage_session(parent, "planner")
        planner.state["planner_only"] = True
        _save_stage_session(parent, "planner", planner)
        generator = _get_stage_session(parent, "generator")

        self.assertNotIn("planner_only", generator.state)
        self.assertEqual(
            generator.state["in_memory"]["messages"],
            [{"role": "user", "content": "previous request"}],
        )

    def test_reset_archives_each_pipeline_stage_context(self):
        manager = ContextManager()
        session = AgentSession(session_id="session-a")
        session.state["_pipeline_stage_contexts"] = {
            "planner": {
                "in_memory": {
                    "messages": [{"role": "assistant", "content": "plan"}]
                },
                "archived_messages": [
                    {"role": "assistant", "content": "older plan"}
                ],
            }
        }

        archived_count = manager.reset_context(session, "session-a")

        self.assertEqual(archived_count, 2)
        self.assertEqual(len(session.state["archived_messages"]), 2)
        self.assertNotIn("_pipeline_stage_contexts", session.state)


    def test_hook_registry_runs_sync_and_async_callbacks_in_order(self):
        registry = HookRegistry()
        calls = []

        def first(payload):
            calls.append(("first", payload["run_id"]))

        async def second(payload):
            calls.append(("second", payload["run_id"]))

        registry.register("before_model_call", first)
        registry.register("before_model_call", second)

        asyncio.run(registry.dispatch("before_model_call", {"run_id": "run-a"}))
        self.assertEqual(calls, [("first", "run-a"), ("second", "run-a")])

    def test_chat_middleware_dispatches_hooks_around_the_model_call(self):
        manager = ContextManager(threshold_tokens=100)
        events = []
        manager.hooks.register("before_model_call", lambda payload: events.append("before"))
        manager.hooks.register("after_model_call", lambda payload: events.append("after"))

        async def run_middleware():
            async with manager.bind("session-a", "run-a"):
                await manager.middleware.process(
                    SimpleNamespace(messages=["hello"], stream=False, result=None),
                    lambda: next_call(),
                )

        async def next_call():
            events.append("model")

        asyncio.run(run_middleware())
        self.assertEqual(events, ["before", "model", "after"])

    def test_live_model_context_compacts_oversized_tool_output(self):
        manager = ContextManager(
            threshold_tokens=2000,
            keep_recent_messages=2,
        )
        messages = [
            Message("system", ["Keep the core instructions."]),
            Message("user", ["Inspect the repository and report the preset files."]),
            Message("tool", ["large tool payload " * 50000]),
        ]
        chat_context = SimpleNamespace(
            messages=messages,
            options={"tools": [{"type": "function"}]},
            stream=False,
            result=None,
        )
        observed_tokens = 0

        async def next_call():
            nonlocal observed_tokens
            observed_tokens = manager.estimate_tokens(list(chat_context.messages))

        async def run_middleware():
            async with manager.bind(
                "session-a",
                "run-a",
                context_window_tokens=10000,
                max_output_tokens=1000,
            ):
                await manager.middleware.process(chat_context, next_call)

        asyncio.run(run_middleware())
        self.assertLess(observed_tokens, 2100)
        # The oversized tool payload is truncated (not discarded) and the
        # genuine user turn is preserved: compaction must never remove the
        # prompt the model is answering (see the user-turn regression tests
        # below for the 400 this prevents on templates that require a user
        # query).
        self.assertIn("… context compacted …", chat_context.messages[-1].text)
        self.assertEqual(len(chat_context.messages), 3)
        self.assertEqual(chat_context.messages[1].role, "user")

    def test_stage_input_preserves_tail_when_over_model_budget(self):
        manager = ContextManager(threshold_tokens=12000)
        original = "prefix " * 50000 + " FINAL TASK: survey and create preset.json"
        compacted = manager.compact_text(
            original,
            context_window_tokens=20000,
            max_output_tokens=2000,
        )

        self.assertLess(len(compacted), len(original))
        self.assertTrue(compacted.startswith("prefix"))
        self.assertTrue(compacted.endswith("preset.json"))
        self.assertIn("request compacted", compacted)

    def test_compaction_never_drops_the_genuine_user_turn(self):
        # Regression: compaction popped messages from the front, removing the
        # original user prompt first. A conversation left with only
        # assistant/tool turns has no genuine user message, and chat
        # templates that require a user query (the Qwen4 basalt runner raises
        # "No user query found in messages." when every user turn is a
        # <tool_response> block) reject the request with a 400. Observed live
        # on long tool-heavy runs whose prompt crossed the compaction
        # threshold mid-tool-loop.
        manager = ContextManager(
            threshold_tokens=1500,
            keep_recent_messages=2,
        )
        messages = [
            Message("system", ["Core instructions."]),
            Message("user", ["Map the repository and review the docs."]),
            Message("assistant", ["I will start by listing the directory." * 400]),
            Message("tool", ["<tool_response>" + "dir listing " * 400 + "</tool_response>"]),
        ]
        chat_context = SimpleNamespace(
            messages=messages,
            options={"tools": [{"type": "function"}]},
            stream=False,
            result=None,
        )

        async def next_call():
            pass

        async def run_middleware():
            async with manager.bind(
                "session-a",
                "run-a",
                context_window_tokens=10000,
                max_output_tokens=500,
            ):
                await manager.middleware.process(chat_context, next_call)

        asyncio.run(run_middleware())

        roles = [getattr(m, "role", None) for m in chat_context.messages]
        genuine_user = [
            m
            for m in chat_context.messages
            if getattr(m, "role", None) == "user"
            and not str(getattr(m, "text", "")).strip().startswith("<tool_response>")
        ]
        self.assertTrue(
            genuine_user,
            f"compaction removed the genuine user turn; roles={roles}",
        )

    def test_compaction_injects_continuation_when_no_user_turn_remains(self):
        # Even when the incoming conversation genuinely has no user turn
        # (unusual shape), the compacted request must stay valid for templates
        # that require one: a minimal continuation prompt is appended rather
        # than sending a user-less request the model rejects with a 400.
        manager = ContextManager(
            threshold_tokens=1500,
            keep_recent_messages=2,
        )
        messages = [
            Message("system", ["Core instructions."]),
            Message("assistant", ["Working on it." * 400]),
            Message("tool", ["<tool_response>" + "result " * 400 + "</tool_response>"]),
        ]
        chat_context = SimpleNamespace(
            messages=messages,
            options={"tools": [{"type": "function"}]},
            stream=False,
            result=None,
        )

        async def next_call():
            pass

        async def run_middleware():
            async with manager.bind(
                "session-a",
                "run-a",
                context_window_tokens=10000,
                max_output_tokens=500,
            ):
                await manager.middleware.process(chat_context, next_call)

        asyncio.run(run_middleware())

        from context_manager import _has_genuine_user_message

        self.assertTrue(
            _has_genuine_user_message(list(chat_context.messages)),
            "compacted request has no genuine user message",
        )

    def test_evaluator_has_no_tool_access(self):
        self.assertFalse(EVALUATOR_CONFIG.has_tools)

    def test_extract_text_and_tool_results_recovers_discarded_tool_output(self):
        # Regression: a generator step that successfully calls a tool (e.g.
        # browser_extract_text) but then writes only a short narration as
        # its final message ("I have the complete article. Let me check the
        # figure/image details...") previously lost the tool's actual
        # content entirely -- _extract_text only reads the final assistant
        # TEXT message, never the separate role="tool" function_result
        # message carrying what the tool actually returned. Observed live:
        # a Redis-cache-article extraction step reported "completed" with
        # that exact narration as its ENTIRE output; zero real page content
        # (headings, concepts, text) survived into the write-up step or the
        # evaluator, so the whole task failed with nothing to summarize.
        result = SimpleNamespace(
            messages=[
                SimpleNamespace(role="user", text="extract the page", contents=[]),
                SimpleNamespace(
                    role="tool",
                    text=None,
                    contents=[
                        {
                            "type": "function_result",
                            "call_id": "call-1",
                            "result": "# Redis Cache\n\nRedis is used as a cache "
                            "for frequently accessed data...",
                        }
                    ],
                ),
                SimpleNamespace(
                    role="assistant",
                    text="I have the complete article. Let me check the "
                    "figure/image details and save the raw extraction.",
                    contents=[],
                ),
            ]
        )

        combined = _extract_text_and_tool_results(result)

        self.assertIn("I have the complete article", combined)
        self.assertIn("Redis is used as a cache", combined)

    def test_extract_text_and_tool_results_falls_back_to_text_only(self):
        # A tool-free turn (e.g. the evaluator, or a generator step that
        # genuinely needed no tools) must still work exactly as plain
        # _extract_text did -- no spurious "## Raw tool output" section.
        result = SimpleNamespace(
            messages=[
                SimpleNamespace(role="assistant", text="no tools needed here", contents=[]),
            ]
        )

        combined = _extract_text_and_tool_results(result)

        self.assertEqual(combined, "no tools needed here")

    def test_run_pipeline_flags_generator_output_truncated_by_length(self):
        # Regression: run_pipeline's generator stage previously had no
        # signal at all when a completion was cut off by max_output_tokens
        # (finish_reason == "length") rather than finishing on its own --
        # the text just stopped mid-sentence, identical in shape to a
        # normal finish. Observed live: a detailed multi-section summary
        # hit the limit partway through; only the outer chat model noticed
        # by reading the dangling sentence. The pipeline's generator_text
        # (and therefore the final composed response) must say so plainly.
        class PlannerAgent:
            async def run(self, prompt, *, session):
                return SimpleNamespace(
                    messages=[
                        SimpleNamespace(
                            role="assistant",
                            text='PLAN: [{"step": 1, "title": "Write summary", '
                            '"detail": "write it", "tools": []}]',
                            contents=[],
                        )
                    ]
                )

        class TruncatedGeneratorAgent:
            async def run(self, prompt, *, session):
                return SimpleNamespace(
                    messages=[
                        SimpleNamespace(
                            role="assistant",
                            text="This summary covers the main po",
                            contents=[],
                        )
                    ],
                    finish_reason="length",
                )

        class EvaluatorAgent:
            async def run(self, prompt, *, session):
                return SimpleNamespace(
                    messages=[
                        SimpleNamespace(
                            role="assistant",
                            text="Incomplete.\nVERDICT: PARTIAL",
                            contents=[],
                        )
                    ]
                )

        async def run():
            parent = AgentSession(session_id="generator-truncated")
            return await run_pipeline(
                "Summarize this article",
                parent,
                planner_agent=PlannerAgent(),
                generator_agent=TruncatedGeneratorAgent(),
                evaluator_agent=EvaluatorAgent(),
                session_id="generator-truncated",
                run_id="run-truncated",
            )

        result = asyncio.run(run())

        self.assertIn("HARNESS NOTICE", result.generator_text)
        self.assertIn("This summary covers the main po", result.generator_text)
        self.assertIn("HARNESS NOTICE", result.response)

    def test_run_pipeline_flags_generator_invocation_limit(self):
        # Regression: when the generator exhausted its inner tool-call budget,
        # agent-framework-core substituted a fixed apology sentence as the
        # "answer" with finish_reason == "stop". Nothing in the pipeline
        # distinguished that from a real result, so a run that did no work read
        # as a normal finish. The notice must replace the sentence, and real
        # tool evidence collected before the stall must survive.
        class PlannerAgent:
            async def run(self, prompt, *, session):
                return SimpleNamespace(
                    messages=[
                        SimpleNamespace(
                            role="assistant",
                            text='PLAN: [{"step": 1, "title": "Investigate", '
                            '"detail": "look it up", "tools": []}]',
                            contents=[],
                        )
                    ]
                )

        class ExhaustedGeneratorAgent:
            async def run(self, prompt, *, session):
                return SimpleNamespace(
                    messages=[
                        SimpleNamespace(
                            role="assistant",
                            text=INVOCATION_LIMIT_FALLBACK_TEXT,
                            contents=[],
                        )
                    ],
                    finish_reason="stop",
                )

        class EvaluatorAgent:
            async def run(self, prompt, *, session):
                return SimpleNamespace(
                    messages=[
                        SimpleNamespace(
                            role="assistant",
                            text="No evidence of completion.\nVERDICT: FAIL",
                            contents=[],
                        )
                    ]
                )

        async def run():
            parent = AgentSession(session_id="generator-invocation-limit")
            return await run_pipeline(
                "Investigate the incident",
                parent,
                planner_agent=PlannerAgent(),
                generator_agent=ExhaustedGeneratorAgent(),
                evaluator_agent=EvaluatorAgent(),
                session_id="generator-invocation-limit",
                run_id="run-invocation-limit",
            )

        result = asyncio.run(run())

        self.assertIn("HARNESS NOTICE", result.generator_text)
        self.assertIn("roundtrip tool-call budget", result.generator_text)
        # The apology sentence itself must not survive as the step's content.
        self.assertNotIn(
            "Function invocation limit reached", result.generator_text
        )
        self.assertNotEqual(result.status, "completed")

    def test_planner_and_evaluator_do_not_send_harness_tools(self):
        class RecordingClient(BaseChatClient):
            def __init__(self):
                super().__init__()
                self.options = []

            async def _inner_get_response(self, *, messages, stream, options, **kwargs):
                self.options.append(options)
                return ChatResponse(messages=[Message(role="assistant", contents=["done"])])

        async def run():
            client = RecordingClient()
            for config in (PLANNER_CONFIG, EVALUATOR_CONFIG):
                agent = build_stage_agent(config, client)
                await agent.run("request", session=agent.create_session())
            return client.options

        options = asyncio.run(run())
        self.assertEqual(len(options), 2)
        for option in options:
            self.assertFalse(option.get("tools"))

    def test_generator_registers_todo_tools_once(self):
        class RecordingClient(BaseChatClient):
            def __init__(self):
                super().__init__()
                self.options = None

            async def _inner_get_response(self, *, messages, stream, options, **kwargs):
                self.options = options
                return ChatResponse(messages=[Message(role="assistant", contents=["done"])])

        async def run():
            client = RecordingClient()
            agent = build_stage_agent(GENERATOR_CONFIG, client)
            await agent.run("request", session=agent.create_session())
            return agent, client.options

        agent, options = asyncio.run(run())
        self.assertEqual(sum(isinstance(p, TodoProvider) for p in agent.context_providers), 1)
        tool_names = [tool.name for tool in options.get("tools", [])]
        self.assertIn("todos_add", tool_names)
        self.assertEqual(len(tool_names), len(set(tool_names)))

    def test_generator_continues_until_todos_are_complete(self):
        class TodoClient(BaseChatClient):
            def __init__(self):
                super().__init__()
                self.calls = 0
                self.provider = None
                self.session = None

            async def _inner_get_response(self, *, messages, stream, options, **kwargs):
                self.calls += 1
                await self.provider.store.save_state(
                    self.session,
                    [TodoItem(id=1, title="Complete task", is_complete=self.calls == 2)],
                    next_id=2,
                    source_id=self.provider.source_id,
                )
                return ChatResponse(messages=[Message(role="assistant", contents=["done"])])

        async def run():
            client = TodoClient()
            agent = build_stage_agent(GENERATOR_CONFIG, client)
            client.provider = next(p for p in agent.context_providers if isinstance(p, TodoProvider))
            client.session = agent.create_session()
            await agent.run("request", session=client.session)
            return client.calls

        self.assertEqual(asyncio.run(run()), 2)

    def test_pipeline_result_supports_failure_shortcuts(self):
        result = PipelineResult(status="incomplete", finish_reason="timeout")
        self.assertEqual(result.status, "incomplete")
        self.assertEqual(result.plan.steps, [])

    def test_planner_output_must_be_structured_json(self):
        plan = parse_plan(
            'PLAN: [\n{"step": 1, "title": "Inspect", "detail": "Read the source", "tools": []}\n]'
        )
        self.assertEqual(plan.steps[0].title, "Inspect")
        with self.assertRaisesRegex(ValueError, "PLAN JSON array"):
            parse_plan("I will inspect the project first.")

    def test_parse_plan_salvages_truncated_array(self):
        # Model stopped after the last complete step without closing the array.
        plan = parse_plan(
            'PLAN: [{"step": 1, "title": "Search", "detail": "Search the web", "tools": ["web_search"]},'
            ' {"step": 2, "title": "Summarize", "detail": "Write summary", "tools": []}'
        )
        self.assertEqual([s.title for s in plan.steps], ["Search", "Summarize"])

    def test_parse_plan_drops_partial_trailing_object(self):
        plan = parse_plan(
            'PLAN: [{"step": 1, "title": "Search", "detail": "Search the web", "tools": []},'
            ' {"step": 2, "title": "Trunc'
        )
        self.assertEqual([s.title for s in plan.steps], ["Search"])

    def test_parse_plan_still_rejects_missing_plan(self):
        with self.assertRaisesRegex(ValueError, "PLAN JSON array"):
            parse_plan("PLAN: no json here")

    def test_parse_plan_recovers_markdown_step_headings_without_plan_sentinel(self):
        # Regression: a planner response that writes a genuinely
        # well-structured multi-step plan in markdown, but never emits the
        # literal "PLAN: [...]" sentinel, previously lost that structure
        # entirely and fell back to a single degenerate step standing in for
        # the whole request (observed live: a 4-part task collapsed to one
        # "Execute request" step that then burned its full step timeout and
        # produced zero output). Recovery from the headings must preserve
        # the model's own decomposition instead of discarding it.
        text = (
            "# Execution Plan \u2014 VideoBrain Help File + UI Integration\n"
            "## Objective\n"
            "Explore the project and write a help file.\n"
            "## Step-by-step plan\n"
            "### Step 1 \u2014 Reconnaissance (structure & manifests)\n"
            "- git status, read package.json and README.\n"
            "\n"
            "### Step 2 \u2014 Determine UI delivery model\n"
            "Check if it is a web app or CLI; inspect routing.\n"
            "\n"
            "### Step 3: Author HELP.md\n"
            "Write the help document covering overview, setup, usage.\n"
        )
        plan = parse_plan(text)
        self.assertEqual(
            [s.title for s in plan.steps],
            [
                "Reconnaissance (structure & manifests)",
                "Determine UI delivery model",
                "Author HELP.md",
            ],
        )
        self.assertIn("git status", plan.steps[0].detail)

    def test_parse_plan_prefers_plan_sentinel_over_markdown_headings(self):
        # If the planner emits BOTH a valid PLAN: sentinel and (coincidentally)
        # text matching "Step N" headings elsewhere, the structured sentinel
        # must win -- markdown recovery is a fallback, not a competing source.
        text = (
            "### Step 99 \u2014 This heading must be ignored\n"
            'PLAN: [{"step": 1, "title": "Inspect", "detail": "Read", "tools": []}]'
        )
        plan = parse_plan(text)
        self.assertEqual([s.title for s in plan.steps], ["Inspect"])

    def test_planner_prompt_does_not_mandate_a_step_count_floor(self):
        # Regression: the prompt previously led with "Break the request into
        # 2-6 concrete, ordered steps" as its FIRST rule, with "a simple
        # request can be a single step" only as a weaker secondary caveat.
        # Observed live: a plain "read this file and summarize it" request
        # got planned into 4 steps (existence check, byte-for-byte read,
        # verbatim-fence emission, sha256 self-check-fidelity) -- each step
        # a full separate model round trip, one of which alone took 58s.
        # Guard against the "2-6 steps" mandate being reintroduced without
        # the single-step carve-out stated at least as strongly.
        prompt = PLANNER_CONFIG.system_prompt
        self.assertNotRegex(
            prompt,
            r"[Bb]reak the request into\s+2-6",
            "planner prompt must not unconditionally require 2+ steps",
        )
        self.assertRegex(
            prompt,
            r"single step",
            "planner prompt must still instruct single-step plans for simple requests",
        )

    def test_planner_prompt_requires_splitting_fetch_from_analysis(self):
        # A "fetch substantial external content THEN analyze/summarize it"
        # request looks like a single simple ask, but the generator's output
        # is capped per step (GENERATOR_CONFIG.max_output_tokens) -- doing
        # the fetch and the analysis in one step risks the analysis being
        # truncated before it's reached. Observed live: a "summarize this
        # webpage, including implications for X" request got planned as one
        # step, fetched the article successfully, then got cut off mid-word
        # with the requested analysis section never written. The prompt
        # must instruct splitting that combination into two steps without
        # contradicting the "simple request = single step" rule above (this
        # split is a token-budget necessity, not an invented verification
        # step).
        self.assertRegex(
            PLANNER_CONFIG.system_prompt,
            r"split that into\s+at least two steps",
        )

    def test_planner_prompt_discourages_exhaustive_verbatim_extraction_for_summaries(self):
        # Follow-up to the split-into-two-steps fix above: splitting alone
        # was NOT sufficient. Verified live: even with a 2-step plan, step 1
        # (extraction) itself demanded exhaustive verbatim capture (full
        # text, lists, code snippets, alt text) that exceeded ONE step's
        # own output budget, so the extraction was truncated and step 2 had
        # nothing complete to summarize from -- the task still failed
        # verification despite the correct step count. The prompt must tell
        # the planner that an extraction step feeding a summary/analysis
        # deliverable should ask for condensed structure+substance, not an
        # exhaustive verbatim dump, unless the user explicitly asked for a
        # verbatim/exact copy.
        self.assertRegex(
            PLANNER_CONFIG.system_prompt,
            r"condensed enough to fit one step",
        )

    def test_run_planner_stage_retries_until_parse_succeeds(self):
        calls = 0

        async def flaky_attempt() -> str:
            nonlocal calls
            calls += 1
            if calls < 3:
                return "I will inspect the project first."
            return 'PLAN: [{"step": 1, "title": "Inspect", "detail": "Read", "tools": []}]'

        async def run():
            return await run_planner_stage(flaky_attempt)

        _, plan = asyncio.run(run())
        self.assertEqual(calls, 3)
        self.assertEqual(plan.steps[0].title, "Inspect")

    def test_run_planner_stage_traces_bounded_response_preview(self):
        traces = []

        async def invalid_attempt() -> str:
            return "unstructured\n" + ("x" * 600)

        async def run():
            await run_planner_stage(
                invalid_attempt,
                max_attempts=1,
                trace_fn=lambda event, **data: traces.append((event, data)),
            )

        with self.assertRaisesRegex(ValueError, "PLAN JSON array"):
            asyncio.run(run())
        self.assertEqual(traces[0][0], "planner_retry")
        self.assertEqual(len(traces[0][1]["response_preview"]), 500)
        self.assertNotIn("\n", traces[0][1]["response_preview"])

    def test_run_planner_stage_raises_after_budget(self):
        async def always_bad() -> str:
            return "no plan"

        async def run():
            await run_planner_stage(always_bad, max_attempts=2)

        with self.assertRaisesRegex(ValueError, "PLAN JSON array"):
            asyncio.run(run())

    def test_run_planner_stage_falls_back_after_parse_failures(self):
        traces = []

        async def invalid_attempt() -> str:
            return "I will research this now."

        async def run():
            return await run_planner_stage(
                invalid_attempt,
                max_attempts=2,
                fallback_detail="Research the requested topic",
                trace_fn=lambda event, **data: traces.append((event, data)),
            )

        plan_text, plan = asyncio.run(run())
        self.assertEqual(plan_text, "I will research this now.")
        self.assertEqual(plan.steps[0].title, "Execute request")
        self.assertEqual(plan.steps[0].detail, "Research the requested topic")
        self.assertEqual(traces[-1][0], "planner_fallback")

    def test_run_planner_stage_does_not_hide_model_failure(self):
        async def failed_attempt() -> str:
            raise RuntimeError("model unavailable")

        async def run():
            await run_planner_stage(
                failed_attempt,
                max_attempts=1,
                fallback_detail="Research the requested topic",
            )

        with self.assertRaisesRegex(RuntimeError, "model unavailable"):
            asyncio.run(run())

    def test_planner_timeout_fails_stage_and_saves_its_context(self):
        class SlowAgent:
            async def run(self, prompt, *, session):
                await asyncio.sleep(1)

        async def run():
            parent = AgentSession(session_id="planner-timeout")
            with patch(
                "pipeline.PLANNER_CONFIG",
                replace(PLANNER_CONFIG, max_seconds=0.001),
            ):
                return await run_pipeline(
                    "Inspect this",
                    parent,
                    planner_agent=SlowAgent(),
                    generator_agent=SlowAgent(),
                    evaluator_agent=SlowAgent(),
                    session_id="planner-timeout",
                    run_id="run-timeout",
                ), parent

        result, parent = asyncio.run(run())
        self.assertEqual(result.status, "failed")
        self.assertIn("planner", result.error)
        self.assertIn("planner", parent.state["_pipeline_stage_contexts"])


class TruncatedToolCallRepairTests(unittest.TestCase):
    """Regressions for the 400 "Unterminated string starting at ..." failure.

    A local model whose output hits the token cap inside a tool call emits
    partial arguments. The client passes a non-mapping arguments string
    through verbatim; servers that re-parse historical tool calls (the
    basalt runner does, to feed its chat template) reject the WHOLE request
    with a 400 carrying the raw JSON error, so one truncated call from an
    earlier step poisons every subsequent request of the run. Observed live
    2026-12-13 on local/spark-qwen4-35b-a3b-basalt (step 2 write_file call
    cut off at the 4096-token cap; step 3 died with the replayed 400).
    """

    @staticmethod
    def _truncated_message() -> dict:
        return {
            "role": "assistant",
            "content": [],
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        # cut off mid-string, exactly like a length-capped
                        # generation: unterminated JSON string at char 84
                        "arguments": '{"file_path":"/opt/x/DOCS.md","content":"# Title\\n\\n> text',
                    },
                }
            ],
        }

    def test_sanitize_replaces_truncated_arguments_with_valid_json(self):
        messages = [self._truncated_message()]
        repaired = sanitize_truncated_tool_calls(messages)
        self.assertEqual(repaired, 1)
        args = messages[0]["tool_calls"][0]["function"]["arguments"]
        parsed = json.loads(args)  # must parse: the 400 source is gone
        self.assertTrue(parsed["_truncated"])
        self.assertIn("write_file", parsed["_note"])
        # tool name and call id survive so the model knows what to retry
        self.assertEqual(messages[0]["tool_calls"][0]["function"]["name"], "write_file")
        self.assertEqual(messages[0]["tool_calls"][0]["id"], "call_1")

    def test_sanitize_keeps_valid_arguments_untouched(self):
        messages = [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {
                            "name": "fs.read",
                            "arguments": '{"path": "/opt/x/README.md"}',
                        },
                    }
                ],
            }
        ]
        self.assertEqual(sanitize_truncated_tool_calls(messages), 0)
        self.assertEqual(
            messages[0]["tool_calls"][0]["function"]["arguments"],
            '{"path": "/opt/x/README.md"}',
        )

    def test_message_preparer_hook_repairs_and_chains(self):
        client = OpenAIChatCompletionClient(
            model="test-model", api_key="test", base_url="http://localhost:1/v1"
        )
        seen: list[list] = []

        def previous(message, prepared):
            seen.append(list(prepared))
            return prepared

        client.message_preparer = previous
        apply_truncated_tool_call_repair(client)

        assistant = Message(
            "assistant",
            [
                Content(
                    type="function_call",
                    call_id="call_1",
                    name="write_file",
                    arguments='{"file_path":"/opt/x.md","content":"cut',
                )
            ],
        )
        prepared = client._build_openai_messages(assistant)
        result = list(client.message_preparer(assistant, prepared))
        args = result[0]["tool_calls"][0]["function"]["arguments"]
        json.loads(args)  # parses cleanly now
        self.assertTrue(json.loads(args)["_truncated"])
        # the chained previous hook still ran on the repaired message
        self.assertEqual(len(seen), 1)
        self.assertTrue(json.loads(seen[0][0]["tool_calls"][0]["function"]["arguments"])["_truncated"])

    def test_build_client_installs_repair_hook(self):
        from app import build_client

        client = build_client("local/spark-qwen4-35b-a3b-basalt")
        self.assertIsNotNone(client.message_preparer)


class UserQueryGuardTests(unittest.TestCase):
    """Regressions for the recurring 400 "No user query found in messages.".

    The basalt runner's embedded chat template rejects any conversation
    whose only user-role turns are <tool_response> blocks. The compaction
    guard in context_manager keeps genuine user turns alive, but this was
    observed live AGAIN on 2026-12-13 right after "Compaction applied" --
    other routes to serialization (session replay, instruction prepending)
    can still produce a user-less aggregate. apply_user_query_guard patches
    the per-request aggregate prep as a last-line defense.
    """

    @staticmethod
    def _tool_response_message() -> Message:
        return Message(
            "user",
            ['<tool_response>{"result": "ok"}</tool_response>'],
        )

    def test_guard_appends_continuation_when_only_tool_responses(self):
        from pipeline import apply_user_query_guard

        client = OpenAIChatCompletionClient(
            model="test-model", api_key="test", base_url="http://localhost:1/v1"
        )
        original = client._prepare_messages_for_openai
        apply_user_query_guard(client)

        messages = [
            Message("system", ["You are a careful assistant."]),
            Message("assistant", "I will run the tool."),
            self._tool_response_message(),
        ]
        result = client._prepare_messages_for_openai(messages)
        self.assertEqual(
            result, original(messages) + [
                {
                    "role": "user",
                    "content": (
                        "Continue from the tool results above: complete the "
                        "current step using the information already gathered."
                    ),
                }
            ],
            "guard must append exactly one continuation user turn",
        )
        self.assertEqual(result[-1]["role"], "user")
        self.assertFalse(result[-1]["content"].startswith("<tool_response>"))
        # The guard appends to a copy; the caller's list is untouched.
        self.assertEqual(len(messages), 3)

    def test_guard_leaves_requests_with_genuine_user_turn_untouched(self):
        from pipeline import apply_user_query_guard

        client = OpenAIChatCompletionClient(
            model="test-model", api_key="test", base_url="http://localhost:1/v1"
        )
        original = client._prepare_messages_for_openai
        apply_user_query_guard(client)

        messages = [
            Message("user", "Please normalize these files."),
            Message("assistant", "On it."),
            self._tool_response_message(),
        ]
        result = client._prepare_messages_for_openai(messages)
        self.assertEqual(result, original(messages))

    def test_guard_recognizes_multicontent_user_turn_as_genuine(self):
        from pipeline import _prepared_dict_has_genuine_user_message

        self.assertTrue(
            _prepared_dict_has_genuine_user_message(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Do the thing."},
                    ],
                }
            )
        )
        self.assertFalse(
            _prepared_dict_has_genuine_user_message(
                {"role": "user", "content": "<tool_response>x</tool_response>"}
            )
        )
        self.assertFalse(
            _prepared_dict_has_genuine_user_message({"role": "assistant", "content": "hi"})
        )

    def test_build_client_installs_user_query_guard(self):
        from app import build_client

        client = build_client("local/spark-qwen4-35b-a3b-basalt")
        prepared = client._prepare_messages_for_openai(
            [Message("user", ["<tool_response>x</tool_response>"])]
        )
        self.assertEqual(prepared[-1]["role"], "user")
        self.assertNotIn("<tool_response>", prepared[-1]["content"])
        prepared = client._build_openai_messages(
            Message(
                "assistant",
                [
                    Content(
                        type="function_call",
                        call_id="call_9",
                        name="shell.exec",
                        arguments='{"command":"echo',
                    )
                ],
            )
        )
        repaired = list(client.message_preparer(Message("assistant", []), prepared))
        json.loads(repaired[0]["tool_calls"][0]["function"]["arguments"])


class MemoryVectorTests(unittest.TestCase):
    def test_vector_literal_uses_postgres_vector_syntax(self):
        self.assertEqual(_vector_literal([0.25, -2.0, 3.5]), "[0.25,-2,3.5]")

    def test_local_embedding_adds_query_instruction_and_checks_dimensions(self):
        seen_inputs = []

        class FakeModel:
            def embed(self, inputs):
                seen_inputs.extend(inputs)
                return iter([[0.25] * EMBEDDING_DIMENSIONS])

        with patch("memory_service._embedding_model", return_value=FakeModel()):
            vector = _embed_sync("find relevant memories", is_query=True)

        self.assertEqual(seen_inputs, [f"{QUERY_INSTRUCTION}find relevant memories"])
        self.assertEqual(len(vector), EMBEDDING_DIMENSIONS)
        self.assertEqual(vector[0], 0.25)

    def test_local_embedding_rejects_unexpected_dimensions(self):
        class FakeModel:
            def embed(self, inputs):
                return iter([[0.25]])

        with patch("memory_service._embedding_model", return_value=FakeModel()):
            with self.assertRaisesRegex(RuntimeError, "dimension mismatch"):
                _embed_sync("memory content")


class MemoryClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_prompt_is_bounded_only_for_memory_search(self):
        requests = []

        class FakeClient:
            def __init__(self, *, base_url, timeout):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc_value, traceback):
                return False

            async def post(self, path, *, json):
                requests.append(json)
                request = httpx.Request("POST", f"http://memory{path}")
                return httpx.Response(200, json={"memories": []}, request=request)

        prompt = "x" * (MAX_MEMORY_QUERY_CHARS + 500)
        with patch("memory_client.httpx.AsyncClient", FakeClient):
            memories = await MemoryServiceClient("http://memory").query("session-a", prompt)

        self.assertEqual(memories, [])
        self.assertEqual(len(requests[0]["query"]), MAX_MEMORY_QUERY_CHARS)
        self.assertEqual(requests[0]["query"], prompt[:MAX_MEMORY_QUERY_CHARS])

    async def test_scoped_query_sends_freshness_and_revision_filters(self):
        requests = []

        class FakeClient:
            def __init__(self, *, base_url, timeout):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc_value, traceback):
                return False

            async def post(self, path, *, json):
                requests.append((path, json))
                request = httpx.Request("POST", f"http://memory{path}")
                return httpx.Response(200, json={"query_id": "q1", "memories": []}, request=request)

        with patch("memory_client.httpx.AsyncClient", FakeClient):
            await MemoryServiceClient("http://memory").query(
                "session-a",
                "find project conventions",
                subject_id="user-a",
                scopes=[{"type": "project", "id": "/opt/project"}],
                current_revision="abc123",
                max_age_days=30,
            )

        payload = requests[0][1]
        self.assertEqual(payload["subject_id"], "user-a")
        self.assertEqual(payload["scopes"], [{"type": "project", "id": "/opt/project"}])
        self.assertEqual(payload["current_revision"], "abc123")
        self.assertFalse(payload["include_revisioned_without_current"])
        self.assertEqual(payload["max_age_days"], 30)

    async def test_purge_defaults_can_be_sent_as_dry_run(self):
        requests = []

        class FakeClient:
            def __init__(self, *, base_url, timeout):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc_value, traceback):
                return False

            async def post(self, path, *, json):
                requests.append((path, json))
                request = httpx.Request("POST", f"http://memory{path}")
                return httpx.Response(200, json={"dry_run": True, "matched_count": 2}, request=request)

        with patch("memory_client.httpx.AsyncClient", FakeClient):
            result = await MemoryServiceClient("http://memory").purge(
                subject_id="user-a",
                scope_type="project",
                scope_id="/opt/project",
                expired_only=True,
                dry_run=True,
            )

        self.assertTrue(result["dry_run"])
        self.assertEqual(requests[0][0], "/memory/purge")


@unittest.skipUnless(
    os.environ.get("RUN_MEMORY_SERVICE_INTEGRATION_TESTS") == "1",
    "requires the configured pgvector database and local embedding model",
)
class MemoryServicePostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_store_query_list_delete_round_trip(self):
        session_id = f"memory-test-{uuid4().hex}"
        subject_id = f"subject-{uuid4().hex}"
        project_scope = f"/opt/test-project-{uuid4().hex}"
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=memory_app),
            base_url="http://test",
        )
        memory_id = None
        try:
            response = await client.post(
                "/memory",
                json={
                    "session_id": session_id,
                    "content": "The project uses a local vector database.",
                    "metadata": {"source": "integration-test"},
                    "subject_id": subject_id,
                    "scope_type": "project",
                    "scope_id": project_scope,
                    "memory_type": "project-fact",
                    "source_uri": "README.md",
                    "confidence": 0.9,
                },
            )
            if response.status_code == 201:
                memory_id = response.json()["memory_id"]
            self.assertEqual(response.status_code, 201)
            duplicate = await client.post(
                "/memory",
                json={
                    "session_id": session_id,
                    "content": "The project uses a local vector database.",
                    "metadata": {"source": "integration-test"},
                    "subject_id": subject_id,
                    "scope_type": "project",
                    "scope_id": project_scope,
                    "memory_type": "project-fact",
                    "source_uri": "README.md",
                    "confidence": 0.9,
                },
            )
            self.assertEqual(duplicate.status_code, 201)
            self.assertEqual(duplicate.json()["memory_id"], memory_id)

            response = await client.post(
                "/memory/query",
                json={
                    "session_id": session_id,
                    "subject_id": subject_id,
                    "scopes": [{"type": "project", "id": project_scope}],
                    "query": "Where are project vectors stored?",
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["memories"][0]["content"], "The project uses a local vector database.")
            self.assertEqual(response.json()["memories"][0]["scope_id"], project_scope)
            self.assertTrue(response.json()["query_id"])

            response = await client.get(
                "/memory",
                params={"subject_id": subject_id, "scope_type": "project", "scope_id": project_scope},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["memories"][0]["metadata"]["source"], "integration-test")
            self.assertEqual(response.json()["memories"][0]["memory_type"], "project-fact")

            response = await client.post(
                "/memory/purge",
                json={
                    "subject_id": subject_id,
                    "scope_type": "project",
                    "scope_id": project_scope,
                    "dry_run": True,
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["matched_count"], 1)
            self.assertEqual(response.json()["matches"][0]["memory_id"], memory_id)
        finally:
            if memory_id is not None:
                response = await client.delete(
                    f"/memory/{memory_id}",
                    params={"session_id": session_id},
                )
                self.assertEqual(response.status_code, 200)
            await client.aclose()


class RemoteSessionStoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_serializes_state_and_preserves_metadata(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={"session_id": "session-a"}, request=request)

        store = RemoteSessionStore("http://session-store")
        store._client = httpx.AsyncClient(
            base_url="http://session-store",
            transport=httpx.MockTransport(respond),
        )
        session = AgentSession(session_id="session-a")
        session.state.update(
            {
                "in_memory": {"messages": [{"role": "user", "content": "hello"}]},
                METADATA_KEY: {"origin": "test"},
            }
        )
        try:
            await store.set("session-a", session)
        finally:
            await store.close()

        self.assertEqual(requests[0].method, "PUT")
        self.assertEqual(
            requests[0].read(),
            b'{"state":{"in_memory":{"messages":[{"role":"user","content":"hello"}]}}}',
        )
        self.assertEqual(
            store._to_agent_session(
                {
                    "session_id": "session-a",
                    "state": {},
                    "metadata": {"origin": "test"},
                }
            ).state[METADATA_KEY],
            {"origin": "test"},
        )

    async def test_get_surfaces_session_service_failures(self):
        store = RemoteSessionStore("http://session-store")
        store._client = httpx.AsyncClient(
            base_url="http://session-store",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    503, text="database unavailable", request=request
                )
            )
        )
        try:
            with self.assertRaisesRegex(SessionStoreError, "HTTP 503"):
                await store.get("session-a")
        finally:
            await store.close()


class SessionServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_put_upserts_session_state_and_metadata(self):
        store = SimpleNamespace(
            validate_session_id=AsyncMock(),
            get=AsyncMock(return_value=None),
            set=AsyncMock(),
            get_meta=AsyncMock(return_value=None),
        )

        with patch.object(session_service, "session_store", store):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=session_service.app),
                base_url="http://test",
            ) as client:
                response = await client.put(
                    "/sessions/session-a",
                    json={
                        "state": {
                            "in_memory": {
                                "messages": [{"role": "user", "content": "hello"}]
                            }
                        },
                        "metadata": {"origin": "test"},
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["metadata"], {"origin": "test"})
        stored_session = store.set.await_args.args[1]
        self.assertEqual(stored_session.state[METADATA_KEY], {"origin": "test"})

    async def test_context_reset_archives_messages_in_postgres_store_state(self):
        session = AgentSession(session_id="session-a")
        session.state.update(
            {
                "in_memory": {
                    "messages": [
                        {"role": "user", "content": "hello"},
                        {"role": "assistant", "content": "world"},
                    ]
                },
                METADATA_KEY: {"origin": "test"},
                "_pipeline_stage_contexts": {
                    "planner": {
                        "in_memory": {
                            "messages": [
                                {"role": "assistant", "content": "plan"}
                            ]
                        },
                        "archived_messages": [
                            {"role": "assistant", "content": "old plan"}
                        ],
                    }
                },
            }
        )
        store = SimpleNamespace(
            validate_session_id=AsyncMock(),
            get=AsyncMock(return_value=session),
            set=AsyncMock(),
            get_meta=AsyncMock(return_value=None),
        )

        with patch.object(session_service, "session_store", store):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=session_service.app),
                base_url="http://test",
            ) as client:
                response = await client.post("/sessions/session-a/reset")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["messages_cleared"], 3)
        self.assertEqual(session.state["in_memory"]["messages"], [])
        self.assertEqual(len(session.state["archived_messages"]), 4)
        self.assertNotIn("_pipeline_stage_contexts", session.state)
        self.assertEqual(session.state[METADATA_KEY], {"origin": "test"})


@unittest.skipUnless(
    os.environ.get("RUN_SESSION_STORE_INTEGRATION_TESTS") == "1",
    "requires the configured Postgres session database",
)
class SessionStorePostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_round_trip_preserves_stage_context_and_reset_archive(self):
        session_id = f"test-session-{uuid4().hex}"
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=session_service.app),
            base_url="http://test",
        )
        try:
            response = await client.put(
                f"/sessions/{session_id}",
                json={
                    "state": {
                        "in_memory": {
                            "messages": [
                                {"role": "user", "content": "request"},
                                {"role": "assistant", "content": "answer"},
                            ]
                        },
                        "_pipeline_stage_contexts": {
                            "planner": {
                                "in_memory": {
                                    "messages": [
                                        {"role": "assistant", "content": "plan"}
                                    ]
                                },
                                "archived_messages": [
                                    {"role": "assistant", "content": "older plan"}
                                ],
                            }
                        },
                    },
                    "metadata": {"source": "integration-test"},
                },
            )
            self.assertEqual(response.status_code, 200)

            response = await client.get(f"/sessions/{session_id}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["metadata"], {"source": "integration-test"})
            self.assertIn("_pipeline_stage_contexts", response.json()["state"])

            response = await client.post(f"/sessions/{session_id}/reset")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["messages_cleared"], 3)

            response = await client.get(f"/sessions/{session_id}")
            state = response.json()["state"]
            self.assertNotIn("_pipeline_stage_contexts", state)
            self.assertEqual(len(state["archived_messages"]), 4)
        finally:
            try:
                await client.delete(f"/sessions/{session_id}")
            finally:
                await client.aclose()


if __name__ == "__main__":
    unittest.main()
