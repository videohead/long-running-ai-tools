import asyncio
import os
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from agent_framework import AgentSession, BaseChatClient, ChatResponse, Message, TodoItem, TodoProvider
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
    PLANNER_CONFIG,
    PipelineResult,
    _get_stage_session,
    _save_stage_session,
    build_stage_agent,
    parse_plan,
    run_pipeline,
    run_planner_stage,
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
        self.assertIn("… context compacted …", chat_context.messages[-1].text)
        self.assertEqual(len(chat_context.messages), 2)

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

    def test_evaluator_has_no_tool_access(self):
        self.assertFalse(EVALUATOR_CONFIG.has_tools)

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


@unittest.skipUnless(
    os.environ.get("RUN_MEMORY_SERVICE_INTEGRATION_TESTS") == "1",
    "requires the configured pgvector database and local embedding model",
)
class MemoryServicePostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_store_query_list_delete_round_trip(self):
        session_id = f"memory-test-{uuid4().hex}"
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
                },
            )
            if response.status_code == 201:
                memory_id = response.json()["memory_id"]
            self.assertEqual(response.status_code, 201)

            response = await client.post(
                "/memory/query",
                json={"session_id": session_id, "query": "Where are project vectors stored?"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["memories"][0]["content"], "The project uses a local vector database.")

            response = await client.get("/memory", params={"session_id": session_id})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["memories"][0]["metadata"]["source"], "integration-test")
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
