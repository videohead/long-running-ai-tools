from types import SimpleNamespace
import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch

from agent_framework import AgentSession
from starlette.requests import Request

from platform_tasks import (
    PlatformTaskCoordinator,
    _platform_failure_summary,
    agent_task_session_id,
)
from pipeline import parse_verdict
from context_manager import context_manager


class FakeAgent:
    def __init__(self, text: str = "") -> None:
        self.text = text
        self.calls = 0

    async def run(self, prompt, session=None):
        self.calls += 1
        return SimpleNamespace(
            messages=[SimpleNamespace(role="assistant", text=self.text, contents=[])]
        )


class FakeGateway:
    def __init__(self) -> None:
        self.submissions = 0
        self.last_submission = {}
        self.status = "queued"
        self.output = {
            "workflow": "agent_v1",
            "agent_status": "completed",
            "verdict": "PASS",
            "verdict_summary": "Evidence satisfies the plan.",
            "response": "Durable work completed.",
        }
        self.trace_payload = {
            "correlation_id": "run-1",
            "backend": {"status": "completed", "logs": []},
        }

    async def submit(self, **kwargs):
        self.submissions += 1
        self.last_submission = kwargs
        return {
            "platform_task_id": f"platform-{self.submissions}",
            "status": "queued",
            "duplicate": False,
        }

    async def get(self, **kwargs):
        return {
            "status": self.status,
            "output": self.output if self.status == "completed" else None,
            "error": None,
        }

    async def cancel(self, **kwargs):
        self.cancelled_with = kwargs
        return {"status": "cancelled"}

    async def trace(self, **kwargs):
        return self.trace_payload


class FakeSessionStore:
    def __init__(self) -> None:
        self.sessions = {}

    async def get(self, session_id):
        return self.sessions.get(session_id)

    async def set(self, session_id, session):
        self.sessions[session_id] = session


PLANNER_TEXT = (
    'PLAN: [{"step":1,"title":"Execute request",'
    '"detail":"Run the approved durable workflow.","tools":[]}]'
)


class PlatformTaskCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gateway = FakeGateway()
        self.store = FakeSessionStore()
        self.planner = FakeAgent(PLANNER_TEXT)
        self.evaluator = FakeAgent("Evidence satisfies the plan.\nVERDICT: PASS")
        self.coordinator = PlatformTaskCoordinator(
            gateway=self.gateway,
            session_store=self.store,
            planner_agent=self.planner,
            evaluator_agent=self.evaluator,
        )

    async def submit(self):
        return await self.coordinator.submit(
            message="Perform durable work",
            subject_id="user-a",
            session_id="session-a",
            correlation_id="run-1",
            model="model-a",
        )

    async def test_submit_authors_plan_and_persists_platform_mapping(self):
        state = await self.submit()

        self.assertEqual(state.platform_task_id, "platform-1")
        self.assertEqual(state.subject_id, "user-a")
        self.assertEqual(state.model, "model-a")
        # The planner now authors the plan for real (single-step plan here, so
        # the request runs monolithic, not orchestrated).
        self.assertEqual(state.plan[0]["title"], "Execute request")
        self.assertEqual(state.mode, "monolithic")
        self.assertEqual(self.planner.calls, 1)
        self.assertEqual(self.gateway.last_submission["subject_id"], "user-a")
        self.assertEqual(
            self.gateway.last_submission["session_id"],
            agent_task_session_id("session-a", "run-1"),
        )
        self.assertEqual(self.gateway.last_submission["model"], "model-a")
        self.assertIn("_platform_task", self.store.sessions["session-a"].state)

    async def test_active_resubmit_does_not_replan_or_readmit(self):
        first = await self.submit()
        second = await self.submit()

        self.assertEqual(second.platform_task_id, first.platform_task_id)
        self.assertEqual(self.gateway.submissions, 1)
        # The planner runs once for the first submit; the resubmit returns the
        # cached active state without re-authoring a plan.
        self.assertEqual(self.planner.calls, 1)

    async def test_terminal_resubmit_preserves_prior_turn_history(self):
        await self.submit()
        self.gateway.status = "completed"
        await self.coordinator.poll("session-a")

        second = await self.coordinator.submit(
            message="Second turn",
            subject_id="user-a",
            session_id="session-a",
            correlation_id="run-2",
            model="model-a",
        )

        history = self.store.sessions["session-a"].state["_platform_task_history"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["correlation_id"], "run-1")
        self.assertEqual(second.correlation_id, "run-2")

    async def test_completed_execution_projects_maf_verdict(self):
        await self.submit()
        self.gateway.status = "completed"

        state = await self.coordinator.poll("session-a")

        self.assertEqual(state.status, "verified")
        self.assertEqual(state.verdict, "PASS")
        self.assertEqual(state.response, "Durable work completed.")
        self.assertEqual(self.evaluator.calls, 0)

    async def test_verified_poll_does_not_evaluate_twice(self):
        await self.submit()
        self.gateway.status = "completed"
        await self.coordinator.poll("session-a")
        state = await self.coordinator.poll("session-a")

        self.assertEqual(state.status, "verified")
        self.assertEqual(self.evaluator.calls, 0)

    async def test_backend_failure_never_runs_evaluator(self):
        await self.submit()
        self.gateway.status = "failed"

        state = await self.coordinator.poll("session-a")

        self.assertEqual(state.status, "failed")
        self.assertEqual(self.evaluator.calls, 0)

    async def test_poll_mirrors_live_tool_activity_from_inner_task(self):
        # The chatbot's delegation card shows what the run actually did
        # (tool calls, failures) via the platform poll response. That data
        # lives on the inner task_runner TaskState and must be mirrored by
        # _enrich_with_live_progress while the gateway reports running.
        async def lookup(session_id):
            return SimpleNamespace(
                step_status=lambda: {
                    "current_step": 1,
                    "total_steps": 2,
                    "steps": [],
                    "completed": 0,
                    "failed": 0,
                },
                progress_pct=10,
                history=["[5s] executing step 1"],
                token_usage={"total_token_count": 1234},
                model_calls=2,
                tool_activity=[
                    {"step": 1, "tool": "list_directory", "error": False},
                    {"step": 1, "tool": "read_file", "error": True},
                ],
            )

        coordinator = PlatformTaskCoordinator(
            gateway=self.gateway,
            session_store=self.store,
            planner_agent=self.planner,
            evaluator_agent=self.evaluator,
            task_state_lookup=lookup,
        )
        await coordinator.submit(
            message="Perform durable work",
            subject_id="user-a",
            session_id="session-a",
            correlation_id="run-1",
            model="model-a",
        )

        state = await coordinator.poll("session-a")

        self.assertEqual(state.status, "executing")
        self.assertEqual(
            state.tool_activity,
            [
                {"step": 1, "tool": "list_directory", "error": False},
                {"step": 1, "tool": "read_file", "error": True},
            ],
        )
        self.assertEqual(state.model_calls, 2)

    async def test_poll_samples_model_throughput_from_litellm(self):
        # The card distinguishes "generating slowly but healthily" from
        # "actually stalled" by mirroring the task model's throughput from
        # LiteLLM's daily-activity API. The first poll establishes the
        # day-to-date baseline (window source); a later poll with grew
        # counters reports the recent delta rate; an unreachable LiteLLM
        # yields None rather than failing the poll.
        async def lookup(session_id):
            return SimpleNamespace(
                step_status=lambda: {
                    "current_step": 1,
                    "total_steps": 1,
                    "steps": [],
                    "completed": 0,
                    "failed": 0,
                },
                progress_pct=10,
                history=["[5s] executing step 1"],
                token_usage={},
                model_calls=1,
                tool_activity=[],
            )

        class FakeActivity:
            # fetch_recent_rate returns None (no spend-log rows in the window)
            # so the daily-aggregate fallback path is exercised. Each fetch
            # returns the model's day-to-date metrics. The second sample adds
            # 1000 completion tokens over 20000 ms => 50 tok/s delta; the
            # third is unreachable (None).
            def __init__(self):
                self.samples = [
                    {"completion_tokens": 5000, "total_response_time_ms": 100000, "timed_requests": 10},
                    {"completion_tokens": 6000, "total_response_time_ms": 120000, "timed_requests": 12},
                    None,
                ]

            async def fetch(self, model):
                return self.samples.pop(0) if self.samples else None

            async def fetch_recent_rate(self, model, *, window_seconds=300):
                return None

        activity = FakeActivity()
        coordinator = PlatformTaskCoordinator(
            gateway=self.gateway,
            session_store=self.store,
            planner_agent=self.planner,
            evaluator_agent=self.evaluator,
            task_state_lookup=lookup,
            activity_client=activity,
        )
        await coordinator.submit(
            message="Perform durable work",
            subject_id="user-a",
            session_id="session-a",
            correlation_id="run-1",
            model="model-a",
        )

        # First poll: no baseline yet -> day-to-date aggregate (window).
        # 5000 completion / 100s = 50 tok/s.
        state = await coordinator.poll("session-a")
        self.assertEqual(state.runner_status["source"], "window")
        self.assertEqual(state.runner_status["tokens_per_s"], 50.0)
        self.assertEqual(state.runner_status["model"], "model-a")

        # Second poll: delta over the window. +1000 tokens / +20s = 50 tok/s.
        state = await coordinator.poll("session-a")
        self.assertEqual(state.runner_status["source"], "delta")
        self.assertEqual(state.runner_status["tokens_per_s"], 50.0)

        # Unreachable LiteLLM: poll still succeeds, rate is None.
        state = await coordinator.poll("session-a")
        self.assertIsNone(state.runner_status)

    async def test_poll_prefers_recent_spend_log_rate_over_daily(self):
        # When /spend/logs/v2 has rows in the recent window, that rate is the
        # primary "what is happening now" signal and wins over the daily
        # aggregate, regardless of what the daily counters say.
        async def lookup(session_id):
            return SimpleNamespace(
                step_status=lambda: {
                    "current_step": 1,
                    "total_steps": 1,
                    "steps": [],
                    "completed": 0,
                    "failed": 0,
                },
                progress_pct=10,
                history=["[5s] executing step 1"],
                token_usage={},
                model_calls=1,
                tool_activity=[],
            )

        class FakeActivity:
            async def fetch(self, model):
                # Daily aggregate would say 10 tok/s -- must NOT be used.
                return {
                    "completion_tokens": 1000,
                    "total_response_time_ms": 100000,
                    "timed_requests": 5,
                }

            async def fetch_recent_rate(self, model, *, window_seconds=300):
                # Spend logs say 80 tok/s over the recent window -- wins.
                return 80.0

        coordinator = PlatformTaskCoordinator(
            gateway=self.gateway,
            session_store=self.store,
            planner_agent=self.planner,
            evaluator_agent=self.evaluator,
            task_state_lookup=lookup,
            activity_client=FakeActivity(),
        )
        await coordinator.submit(
            message="Perform durable work",
            subject_id="user-a",
            session_id="session-a",
            correlation_id="run-1",
            model="model-a",
        )

        state = await coordinator.poll("session-a")
        self.assertEqual(state.runner_status["source"], "recent")
        self.assertEqual(state.runner_status["tokens_per_s"], 80.0)

    async def test_activity_client_strips_v1_suffix_and_filters_by_model(self):
        from platform_tasks import LiteLLMActivityClient

        client = LiteLLMActivityClient("http://127.0.0.1:4200/v1", "test-key")
        self.assertEqual(client.base_url, "http://127.0.0.1:4200")
        # No model -> no request, None (never hits LiteLLM for an empty model).
        self.assertIsNone(await client.fetch(""))

    async def test_cancel_projects_cancelled_and_calls_gateway(self):
        # The user-facing "stop" control: cancel must call the gateway and
        # project the state to "cancelled" immediately, so the chatbot's poll
        # loop and delegation card see the terminal state without waiting for
        # a gateway round-trip.
        await self.submit()

        state = await self.coordinator.cancel("session-a")

        self.assertEqual(state.status, "cancelled")
        self.assertEqual(state.gateway_status, "cancelled")
        self.assertEqual(
            self.gateway.cancelled_with,
            {"subject_id": "user-a", "platform_task_id": "platform-1"},
        )
        # A later poll must not resurrect or re-evaluate a cancelled task.
        repoll = await self.coordinator.poll("session-a")
        self.assertEqual(repoll.status, "cancelled")

    async def test_cancel_is_idempotent_on_terminal_state(self):
        await self.submit()
        self.gateway.status = "completed"
        await self.coordinator.poll("session-a")

        state = await self.coordinator.cancel("session-a")

        # Already verified: cancel is a no-op and must not call the gateway.
        self.assertEqual(state.status, "verified")
        self.assertFalse(hasattr(self.gateway, "cancelled_with"))

    def test_platform_failure_summary_extracts_actionable_marker(self):
        summary = _platform_failure_summary(
            "RuntimeError: wrapped\n"
            'task_platform_failure={"category":"timeout",'
            '"code":"agent_framework.planner_timeout","retryable":true,'
            '"outcome_ambiguous":false,'
            '"summary":"Planner timed out before host work started."}'
        )

        self.assertIn("Planner timed out before host work started.", summary)
        self.assertIn("agent_framework.planner_timeout", summary)
        self.assertIn("Safe to retry", summary)
        self.assertNotIn("RuntimeError", summary)

    async def test_embedded_maf_partial_verdict_is_non_passing(self):
        await self.submit()
        self.gateway.status = "completed"
        self.gateway.output.update(
            verdict="PARTIAL",
            verdict_summary="Evaluator unavailable.",
            response="Execution completed but verification was partial.",
        )
        state = await self.coordinator.poll("session-a")

        self.assertEqual(state.status, "partial")
        self.assertEqual(state.verdict, "PARTIAL")
        self.assertEqual(state.verdict_summary, "Evaluator unavailable.")
        self.assertEqual(self.evaluator.calls, 0)

    async def test_multi_step_plan_fans_out_into_per_step_child_tasks(self):
        self.planner.text = (
            'PLAN: [{"step":1,"title":"Read files","detail":"inspect",'
            '"tools":["read_file"]},{"step":2,"title":"Write",'
            '"detail":"mutate","tools":["edit_file"]}]'
        )

        state = await self.submit()

        # A genuine multi-step plan is orchestrated: one child task per step,
        # each carrying that step's title as a readable label.
        self.assertEqual(state.mode, "orchestrated")
        self.assertEqual(len(state.plan), 2)
        self.assertEqual(state.plan[0]["title"], "Read files")
        self.assertEqual(state.plan[1]["title"], "Write")
        self.assertEqual(len(state.child_task_ids), 1)
        self.assertEqual(self.gateway.submissions, 1)
        self.assertEqual(self.planner.calls, 1)
        self.gateway.status = "completed"
        state = await self.coordinator.poll("session-a")
        self.assertEqual(len(state.child_task_ids), 2)
        self.assertEqual(self.gateway.submissions, 2)
        self.assertIn("Prior step evidence", self.gateway.last_submission["message"])
        self.assertIn("Durable work completed.", self.gateway.last_submission["message"])
        state = await self.coordinator.poll("session-a")
        self.assertEqual(state.status, "verified")
        self.assertIn("Durable work completed.", state.response)

    async def test_cancel_orchestrated_run_cancels_children_not_parent_placeholder(self):
        self.planner.text = 'PLAN: [{"step":1,"title":"Read","detail":"read","tools":[]},{"step":2,"title":"Write","detail":"write","tools":[]}]'
        state = await self.submit()
        cancelled = await self.coordinator.cancel("session-a")
        self.assertEqual(cancelled.status, "cancelled")
        self.assertEqual(self.gateway.cancelled_with["platform_task_id"], state.child_task_ids[0])

    async def test_failed_child_verdict_does_not_launch_next_step(self):
        self.planner.text = 'PLAN: [{"step":1,"title":"Read","detail":"read","tools":[]},{"step":2,"title":"Write","detail":"write","tools":[]}]'
        await self.submit()
        self.gateway.status = "completed"
        self.gateway.output["verdict"] = "FAIL"
        state = await self.coordinator.poll("session-a")
        self.assertEqual(state.status, "failed")
        self.assertEqual(self.gateway.submissions, 1)

    async def test_planner_outage_falls_back_to_monolithic_single_step(self):
        async def fail(prompt, session=None):
            raise RuntimeError("model unavailable")

        self.planner.run = fail

        state = await self.submit()

        # A planner outage never blocks submission: the request falls back to a
        # single monolithic step and still submits exactly one task.
        self.assertEqual(self.gateway.submissions, 1)
        self.assertEqual(state.mode, "monolithic")
        self.assertEqual(len(state.plan), 1)
        self.assertEqual(state.plan[0]["title"], "Execute request")
        self.assertEqual(state.plan[0]["tools"], [])

    def test_verdict_parser_accepts_markdown_emphasis(self):
        verdict, summary = parse_verdict("Evidence is insufficient.\n**VERDICT: FAIL**")

        self.assertEqual(verdict, "FAIL")
        self.assertIn("Evidence is insufficient", summary)


class PlatformTaskRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_resume_chat_task_checks_owner_and_preserves_runner(self):
        from unittest.mock import patch, Mock

        state = self.service.TaskState(task_id="paused-task", session_id="chat", run_id="run",
                                       message="work", chat_id="chat", subject_id="owner", status="paused")
        session = AgentSession(session_id="chat")
        await self.store.set("chat", session)
        runner = SimpleNamespace(task=state, resume=Mock(), _checkpoint=AsyncMock())
        with patch.object(self.service, "session_store", self.store), \
             patch.object(self.service, "_load_task_state_async", AsyncMock(return_value=state)), \
             patch.object(self.service.task_registry, "get", return_value=runner):
            request = self.service.TaskResumeRequest(user_input="Use @play-platform")
            with self.assertRaises(self.service.HTTPException) as denied:
                await self.service.resume_chat_task("chat", "other", request)
            self.assertEqual(denied.exception.status_code, 404)
            result = await self.service.resume_chat_task("chat", "owner", request)
            self.assertEqual(result["task_id"], "paused-task")
            runner.resume.assert_called_once_with("Use @play-platform")
            runner._checkpoint.assert_awaited_once()

    async def asyncSetUp(self):
        os.environ.setdefault("OPENAI_API_KEY", "test-key")
        import app as service

        self.service = service
        self.gateway = FakeGateway()
        self.store = FakeSessionStore()
        self.coordinator = PlatformTaskCoordinator(
            gateway=self.gateway,
            session_store=self.store,
            planner_agent=FakeAgent(PLANNER_TEXT),
            evaluator_agent=FakeAgent("Verified.\nVERDICT: PASS"),
        )
        self.original_coordinator = service._platform_coordinator
        service._platform_coordinator = lambda model=None: self.coordinator

    async def asyncTearDown(self):
        self.service._platform_coordinator = self.original_coordinator

    def http_request(self):
        return Request({"type": "http", "headers": []})

    async def test_submit_route_returns_authored_platform_state(self):
        request = self.service.PlatformTaskSubmitRequest(
            message="Perform durable work",
            subject_id="user-a",
            session_id="route-session",
            run_id="route-run",
        )

        response = await self.service.submit_platform_task(request, self.http_request())

        # Submit is async (202 + background intake): the immediate response is a
        # routing placeholder, not the authored state.
        self.assertEqual(response.session_id, "route-session")
        self.assertEqual(response.correlation_id, "route-run")
        self.assertEqual(response.status, "routing")

        # Let the background intake task run, then the authored state is in the
        # store with the gateway's platform task id.
        if self.coordinator._background_tasks:
            await asyncio.gather(*self.coordinator._background_tasks, return_exceptions=True)
        state = await self.coordinator.poll("route-session")
        self.assertEqual(state.platform_task_id, "platform-1")
        self.assertEqual(state.correlation_id, "route-run")

    async def test_poll_route_hides_task_from_other_subject(self):
        request = self.service.PlatformTaskSubmitRequest(
            message="Perform durable work",
            subject_id="user-a",
            session_id="route-session",
            run_id="route-run",
        )
        await self.service.submit_platform_task(request, self.http_request())

        with self.assertRaises(self.service.HTTPException) as raised:
            await self.service.poll_platform_task("route-session", "user-b")

        self.assertEqual(raised.exception.status_code, 404)

    async def test_task_submit_readopts_terminal_matching_run(self):
        task = self.service.TaskState(
            task_id="existing-task",
            session_id="idempotent-session",
            run_id="same-run",
            message="Perform work",
            status=self.service.COMPLETED,
        )
        original_loader = self.service._load_task_state_async

        async def load_task_state(session_id, task_id=None):
            return task

        self.service._load_task_state_async = load_task_state
        try:
            response = await self.service.submit_task(
                self.service.TaskSubmitRequest(
                    message="Perform work",
                    session_id="idempotent-session",
                    run_id="same-run",
                )
            )
        finally:
            self.service._load_task_state_async = original_loader

        self.assertEqual(response.task_id, "existing-task")
        self.assertEqual(response.status, self.service.COMPLETED)
        self.assertIn("idempotent", response.message)

    async def test_langgraph_tool_requires_platform_lineage(self):
        result = await self.service.langgraph_submit("normalize_text", " Hello ")

        self.assertIn("no authenticated platform-task lineage", result)

    async def test_langgraph_tool_propagates_trusted_lineage(self):
        gateway = AsyncMock()
        gateway.submit_langgraph.return_value = {
            "platform_task_id": "child-platform-1",
            "status": "queued",
        }
        gateway.get.return_value = {
            "status": "completed",
            "output": {"normalized_message": "hello"},
            "error": None,
        }

        with patch.object(self.service, "TaskGatewayClient", return_value=gateway):
            async with context_manager.bind(
                "inner-session",
                "parent-run",
                "user-a",
                "maf-task-1",
                "chat-a",
            ):
                result = await self.service.langgraph_submit(
                    "normalize_text", " Hello "
                )

        submitted = gateway.submit_langgraph.await_args.kwargs
        self.assertEqual(submitted["subject_id"], "user-a")
        self.assertEqual(submitted["chat_id"], "chat-a")
        self.assertEqual(submitted["parent_run_id"], "parent-run")
        self.assertEqual(submitted["parent_task_id"], "maf-task-1")
        self.assertIsNone(submitted["project_id"])
        self.assertIn('"platform_task_id":"child-platform-1"', result)
        self.assertIn('"normalized_message":"hello"', result)

    async def test_retrieval_graph_requires_and_propagates_project_scope(self):
        async with context_manager.bind(
            "inner-session", "parent-run", "user-a", "maf-task-1", "chat-a"
        ):
            missing = await self.service.langgraph_submit(
                "retrieval_answer", "Question"
            )
        self.assertIn("requires project_id", missing)

        gateway = AsyncMock()
        gateway.submit_langgraph.return_value = {
            "platform_task_id": "retrieval-child-1",
            "status": "queued",
        }
        gateway.get.return_value = {
            "status": "completed",
            "output": {"retrieval_evidence": [], "evidence_sufficient": False},
            "error": None,
        }
        with patch.object(self.service, "TaskGatewayClient", return_value=gateway):
            async with context_manager.bind(
                "inner-session", "parent-run", "user-a", "maf-task-1", "chat-a"
            ):
                result = await self.service.langgraph_submit(
                    "retrieval_answer",
                    "How is this project validated?",
                    "audiobrain",
                )

        submitted = gateway.submit_langgraph.await_args.kwargs
        self.assertEqual(submitted["project_id"], "audiobrain")
        self.assertIn('"platform_task_id":"retrieval-child-1"', result)

    async def test_langgraph_tool_cancels_child_with_parent(self):
        gateway = AsyncMock()
        gateway.submit_langgraph.return_value = {
            "platform_task_id": "child-platform-1",
            "status": "queued",
        }
        gateway.get.return_value = {"status": "running"}

        with patch.object(self.service, "TaskGatewayClient", return_value=gateway):
            async with context_manager.bind(
                "inner-session",
                "parent-run",
                "user-a",
                "maf-task-1",
                "chat-a",
            ):
                execution = asyncio.create_task(
                    self.service.langgraph_submit("normalize_text", " Hello ")
                )
                await asyncio.sleep(0)
                execution.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await execution

        gateway.cancel.assert_awaited_once_with(
            subject_id="user-a",
            platform_task_id="child-platform-1",
        )


if __name__ == "__main__":
    unittest.main()