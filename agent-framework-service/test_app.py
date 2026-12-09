import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException

os.environ["OPENAI_API_KEY"] = "test-key"

from agent_framework import (
    AgentResponse,
    AgentSession,
    BaseChatClient,
    ChatResponse,
    Message,
    TodoItem,
    TodoProvider,
    create_harness_agent,
)

import app as service


class ScriptedClient(BaseChatClient):
    def __init__(self, provider: TodoProvider, session: AgentSession, *, complete_on_second: bool):
        super().__init__()
        self.provider = provider
        self.session = session
        self.complete_on_second = complete_on_second
        self.calls = 0

    async def _inner_get_response(self, *, messages, stream, options, **kwargs):
        self.calls += 1
        complete = self.complete_on_second and self.calls >= 2
        await self.provider.store.save_state(
            self.session,
            [TodoItem(id=1, title="Integrate and validate", is_complete=complete)],
            next_id=2,
            source_id=self.provider.source_id,
        )
        return ChatResponse(
            messages=[Message(role="assistant", contents=["Validated changes." if complete else "Let me continue."])],
            finish_reason="stop",
        )


class HarnessCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_readiness_does_not_wait_for_advisory_model_router_probe(self):
        healthy = {"status": "ok", "checked_at": "test", "latency_ms": 1, "detail": "ok"}
        with patch.object(service, "_probe", new=AsyncMock(return_value=healthy)), patch.object(
            service, "_probe_model_router_health", new=AsyncMock()
        ) as router, patch.dict(service.mcp_runtime, {"connected": True}):
            result = await service.ready()
        self.assertEqual(result["status"], "ready")
        router.assert_not_awaited()

    async def make_run(self, *, complete_on_second: bool):
        provider = TodoProvider()
        session = AgentSession()
        client = ScriptedClient(provider, session, complete_on_second=complete_on_second)

        def local_harness(*args, **kwargs):
            kwargs.update(
                tools=[],
                background_agents=[],
                todo_provider=provider,
                disable_web_search=True,
                disable_tool_auto_approval=True,
            )
            return create_harness_agent(*args, **kwargs)

        with patch.object(service, "build_client", return_value=client), patch.object(
            service, "create_harness_agent", side_effect=local_harness
        ):
            agent = service.build_agent(service.mcp_tool)
        result = await agent.run("Implement and validate the change.", session=session)
        return client, session, agent, result

    async def test_continues_after_progress_only_response(self):
        client, session, agent, result = await self.make_run(complete_on_second=True)
        self.assertEqual(client.calls, 2)
        outcome = await service.run_outcome(result, session, agent)
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(outcome["response"], "Validated changes.")
        self.assertEqual(outcome["pending_tasks"], [])

    async def test_unfinished_work_is_bounded_and_incomplete(self):
        client, session, agent, result = await self.make_run(complete_on_second=False)
        self.assertEqual(client.calls, service.MAX_RUN_ITERATIONS)
        outcome = await service.run_outcome(result, session, agent)
        self.assertEqual(outcome["status"], "incomplete")
        self.assertEqual(outcome["pending_tasks"], ["Integrate and validate"])
        # The response must be a structured status report, not the raw
        # progress-only final message, so users can see what remains and why.
        self.assertIn("Run status", outcome["response"])
        self.assertIn("Not completed (1)", outcome["response"])
        self.assertIn("Integrate and validate", outcome["response"])
        self.assertIn("Let me continue.", outcome["response"])

    async def test_timeout_reports_possible_partial_changes(self):
        _, session, agent, _ = await self.make_run(complete_on_second=False)
        outcome = await service.run_outcome(None, session, agent, timed_out=True)
        self.assertEqual(outcome["status"], "incomplete")
        self.assertEqual(outcome["finish_reason"], "timeout")
        self.assertIn("timed out", outcome["response"])
        self.assertIn("Not completed (1)", outcome["response"])
        self.assertIn("Integrate and validate", outcome["response"])
        self.assertEqual(outcome["pending_tasks"], ["Integrate and validate"])

    async def test_token_limit_is_not_completion_even_with_no_open_tasks(self):
        _, session, agent, _ = await self.make_run(complete_on_second=True)
        result = AgentResponse(
            messages=[Message(role="assistant", contents=["Partial report"])],
            finish_reason="length",
        )
        outcome = await service.run_outcome(result, session, agent)
        self.assertEqual(outcome["status"], "incomplete")

    async def test_empty_report_is_not_completion(self):
        _, session, agent, _ = await self.make_run(complete_on_second=True)
        outcome = await service.run_outcome(
            AgentResponse(finish_reason="stop"), session, agent
        )
        self.assertEqual(outcome["status"], "incomplete")
        self.assertIn("without a final report", outcome["response"])

    async def test_does_not_substitute_earlier_progress_for_empty_final_report(self):
        _, session, agent, _ = await self.make_run(complete_on_second=True)
        result = AgentResponse(
            messages=[
                Message(role="assistant", contents=["I will implement this."]),
                Message(role="assistant", contents=[]),
            ],
            finish_reason="stop",
        )
        outcome = await service.run_outcome(result, session, agent)
        self.assertEqual(outcome["status"], "incomplete")
        self.assertNotIn("I will implement", outcome["response"])

    async def test_endpoint_saves_partial_session_on_deadline(self):
        session = service.agent.create_session(session_id="timeout-regression")
        store = AsyncMock()
        store.get.return_value = session

        async def slow_pipeline(*args, **kwargs):
            session.state["partial_change"] = True
            await asyncio.sleep(1)

        with patch.object(service, "session_store", store), patch.object(
            service, "MAX_RUN_SECONDS", 0.01
        ), patch.object(service.memory_client, "query", new=AsyncMock(return_value=[])), patch.object(
            service, "run_pipeline", side_effect=slow_pipeline
        ):
            response = await service.chat(
                service.ChatRequest(
                    message="Implement the task",
                    session_id=session.session_id,
                    workflow="coding",
                )
            )
        self.assertEqual(response.status, "incomplete")
        self.assertEqual(response.finish_reason, "timeout")
        self.assertTrue(session.state["partial_change"])
        store.set.assert_awaited_once_with(session.session_id, session)

    async def test_rejects_overlapping_runs_without_starting_another(self):
        started = asyncio.Event()
        finish = asyncio.Event()

        async def blocked_run(req, session_id):
            started.set()
            await finish.wait()
            return service.ChatResponse(
                response="Done", session_id=session_id, model="test",
                status="completed", finish_reason="stop",
            )

        request = service.ChatRequest(message="Run", session_id="overlap-test")
        with patch.object(service, "run_chat", side_effect=blocked_run) as run:
            first = asyncio.create_task(service.chat(request))
            await started.wait()
            try:
                with self.assertRaises(HTTPException) as caught:
                    await service.chat(request)
                self.assertEqual(caught.exception.status_code, 409)
                self.assertEqual(run.call_count, 1)
            finally:
                finish.set()
                await first
        self.assertNotIn("overlap-test", service.active_sessions)

    async def test_failed_run_releases_conversation_guard(self):
        request = service.ChatRequest(message="Run", session_id="failed-run-test")
        with patch.object(service, "run_chat", side_effect=RuntimeError("test failure")):
            with self.assertRaisesRegex(RuntimeError, "test failure"):
                await service.chat(request)
        self.assertNotIn("failed-run-test", service.active_sessions)

    async def test_failed_run_preserves_partial_session(self):
        session = service.agent.create_session(session_id="failed-state-test")
        store = AsyncMock()
        store.get.return_value = session

        async def failed_pipeline(*args, **kwargs):
            session.state["partial_change"] = True
            raise RuntimeError("test failure after a change")

        with patch.object(service, "session_store", store), patch.object(
            service.memory_client, "query", new=AsyncMock(return_value=[])
        ), patch.object(
            service, "run_pipeline", side_effect=failed_pipeline
        ):
            with self.assertRaises(HTTPException) as caught:
                await service.chat(
                    service.ChatRequest(
                        message="Implement",
                        session_id=session.session_id,
                        workflow="coding",
                    )
                )
        self.assertEqual(caught.exception.status_code, 502)
        store.set.assert_awaited_once_with(session.session_id, session)
        self.assertTrue(session.state["partial_change"])

    async def test_failed_planner_returns_compatible_incomplete_report(self):
        session = service.agent.create_session(session_id="failed-planner-test")
        store = AsyncMock()
        store.get.return_value = session
        result = service.PipelineResult(
            status="failed",
            error="planner: Planner response must include a non-empty PLAN JSON array.",
        )
        with patch.object(service, "session_store", store), patch.object(
            service.memory_client, "query", new=AsyncMock(return_value=[])
        ), patch.object(service, "run_pipeline", new=AsyncMock(return_value=result)):
            response = await service.chat(
                service.ChatRequest(message="Research", session_id=session.session_id)
            )
        self.assertEqual(response.status, "incomplete")
        self.assertEqual(response.finish_reason, "error")
        self.assertIn("planner:", response.response)
        store.set.assert_awaited_once_with(session.session_id, session)


class SweepOrphanedTasksTests(unittest.IsolatedAsyncioTestCase):
    def _session_with_task(self, session_id: str, status: str) -> AgentSession:
        session = AgentSession(session_id=session_id)
        session.state[service.TASK_STATE_KEY] = {
            "task_id": f"task-{session_id}",
            "session_id": session_id,
            "run_id": f"run-{session_id}",
            "message": "work",
            "status": status,
        }
        return session

    async def test_flips_active_but_not_terminal_tasks(self):
        active = self._session_with_task("s-active", service.RUNNING)
        done = self._session_with_task("s-done", service.COMPLETED)
        store = AsyncMock()
        store.list_sessions = AsyncMock(
            return_value=[{"session_id": "s-active"}, {"session_id": "s-done"}]
        )

        async def fake_get(sid):
            return {"s-active": active, "s-done": done}[sid]

        store.get = AsyncMock(side_effect=fake_get)
        store.set = AsyncMock()

        with patch.object(service, "session_store", store):
            swept = await service.sweep_orphaned_tasks()

        self.assertEqual(swept, 1)
        self.assertEqual(active.state[service.TASK_STATE_KEY]["status"], service.PAUSED)
        self.assertEqual(active.state[service.TASK_STATE_KEY]["finish_reason"], "interrupted")
        # Only the orphan was rewritten; the completed task is untouched.
        store.set.assert_awaited_once_with("s-active", active)
        self.assertEqual(done.state[service.TASK_STATE_KEY]["status"], service.COMPLETED)

    async def test_skips_when_session_store_unavailable(self):
        store = AsyncMock()
        store.list_sessions = AsyncMock(side_effect=service.SessionStoreError("down"))
        with patch.object(service, "session_store", store):
            self.assertEqual(await service.sweep_orphaned_tasks(), 0)

if __name__ == "__main__":
    unittest.main()
