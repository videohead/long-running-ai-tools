import asyncio
import unittest

from task_platform.contracts import SmokeTaskInput
from task_platform.engines.agent_framework import AgentFrameworkClient
from task_platform.engines.agent_framework import AgentFrameworkTaskError


class AgentFrameworkClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_execute_submits_and_projects_verified_result(self) -> None:
        client = AgentFrameworkClient(poll_interval_seconds=0)
        calls = []
        responses = iter(
            [
                {"task_id": "maf-1"},
                {"status": "running"},
                {
                    "status": "completed",
                    "verdict": "PASS",
                    "verdict_summary": "verified",
                    "response": "done",
                },
            ]
        )

        async def request(method, path, payload=None, subject_id=None):
            calls.append((method, path, payload, subject_id))
            return next(responses)

        client._request = request
        result = await client.execute(
            SmokeTaskInput(
                request_id="run-1",
                message="Perform durable work",
                workflow="agent_v1",
                session_id="session-1",
                subject_id="user-1",
            )
        )

        self.assertEqual(result.agent_task_id, "maf-1")
        self.assertEqual(result.verdict, "PASS")
        self.assertEqual(result.response, "done")
        self.assertEqual(calls[0][2]["run_id"], "run-1")
        self.assertEqual(calls[0][2]["session_id"], "session-1")
        self.assertEqual(calls[0][3], "user-1")

    async def test_execute_propagates_cancellation(self) -> None:
        client = AgentFrameworkClient(poll_interval_seconds=60)
        cancelled = asyncio.Event()

        async def request(method, path, payload=None, subject_id=None):
            if method == "POST" and path == "/tasks":
                return {"task_id": "maf-1"}
            if method == "POST" and path == "/tasks/maf-1/cancel":
                cancelled.set()
                return {"status": "cancelling"}
            return {"status": "running"}

        client._request = request
        execution = asyncio.create_task(
            client.execute(
                SmokeTaskInput(
                    request_id="run-1",
                    message="Perform durable work",
                    workflow="agent_v1",
                    session_id="session-1",
                    subject_id="user-1",
                )
            )
        )
        await asyncio.sleep(0)
        execution.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await execution
        self.assertTrue(cancelled.is_set())

    async def test_execute_preserves_planner_timeout_classification(self) -> None:
        client = AgentFrameworkClient(poll_interval_seconds=0)
        responses = iter(
            [
                {"task_id": "maf-timeout"},
                {
                    "error": (
                        "Planner model call timed out after 120 seconds on each of 3 attempts "
                        "while waiting on LiteLLM. No plan was created and no host work started."
                    ),
                    "finish_reason": "error",
                    "last_event": "task finished",
                    "status": "failed",
                    "total_steps": 0,
                },
            ]
        )

        async def request(method, path, payload=None, subject_id=None):
            return next(responses)

        client._request = request
        with self.assertRaises(AgentFrameworkTaskError) as caught:
            await client.execute(
                SmokeTaskInput(
                    request_id="run-timeout",
                    message="Perform durable work",
                    workflow="agent_v1",
                    session_id="session-timeout",
                    subject_id="user-1",
                )
            )

        classification = caught.exception.failure_classification
        self.assertEqual(classification.code, "agent_framework.planner_timeout")
        self.assertEqual(classification.category, "timeout")
        self.assertTrue(classification.retryable)
        self.assertFalse(classification.outcome_ambiguous)
        self.assertIn("No plan was created", classification.summary)


if __name__ == "__main__":
    unittest.main()