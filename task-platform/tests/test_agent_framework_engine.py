import asyncio
import unittest

from task_platform.contracts import SmokeTaskInput
from task_platform.engines.agent_framework import AgentFrameworkClient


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


if __name__ == "__main__":
    unittest.main()