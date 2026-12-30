"""Regression tests for the long-running TaskRunner.

These cover the pause/resume gate and the total-time budget, both of which the
runner advertised but did not previously enforce, plus a happy-path completion.
"""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from task_runner import (
    CANCELLED,
    COMPLETED,
    FAILED,
    PAUSED,
    TaskRunner,
    TaskState,
)

# A planner output that parse_plan accepts: two concrete steps.
PLAN_TEXT = (
    "Here is the plan.\n"
    'PLAN: [{"step": 1, "title": "First step", "detail": "do the first thing", '
    '"tools": []}, {"step": 2, "title": "Second step", "detail": "do the second '
    'thing", "tools": []}]'
)


def _assistant(text: str) -> SimpleNamespace:
    """Minimal assistant message that pipeline._extract_text understands."""
    return SimpleNamespace(role="assistant", text=text, contents=[])


def _tool_result(result) -> SimpleNamespace:
    return SimpleNamespace(
        role="tool",
        contents=[SimpleNamespace(type="function_result", result=result)],
    )


def _function_call(name: str, call_id: str) -> SimpleNamespace:
    """Minimal assistant-message content item for a tool invocation."""
    return SimpleNamespace(
        type="function_call", name=name, call_id=call_id, arguments="{}"
    )


class FakeAgent:
    """Stand-in for a MAF Agent: async run() -> object with .messages.

    side_effect(call_index) runs before each response, letting a test drive
    pause/cancel from inside a step.
    """

    def __init__(self, text: str, side_effect=None) -> None:
        self._text = text
        self._side_effect = side_effect
        self.calls = 0

    async def run(self, prompt, session=None):
        self.calls += 1
        if self._side_effect is not None:
            self._side_effect(self.calls)
        return SimpleNamespace(messages=[_assistant(self._text)])


class ToolCallAgent(FakeAgent):
    """Generator stand-in whose turn includes real tool-call content items."""

    def __init__(self, text: str, calls: list[tuple[str, str]], results: list) -> None:
        super().__init__(text)
        self._calls = calls
        self._results = results

    async def run(self, prompt, session=None):
        self.calls += 1
        messages = [
            SimpleNamespace(
                role="assistant",
                text=None,
                contents=[_function_call(name, call_id) for name, call_id in self._calls],
            )
        ]
        for (name, call_id), result in zip(self._calls, self._results):
            messages.append(
                SimpleNamespace(
                    role="tool",
                    contents=[
                        SimpleNamespace(
                            type="function_result", call_id=call_id, result=result
                        )
                    ],
                )
            )
        messages.append(_assistant(self._text))
        return SimpleNamespace(messages=messages)


class _FakeResponseStream:
    """Minimal stand-in for MAF's ResponseStream: async-iterable updates plus
    get_final_response(), mirroring the real API the runner consumes."""

    def __init__(self, updates: list, final) -> None:
        self._updates = updates
        self._final = final

    def __aiter__(self):
        async def _gen():
            for update in self._updates:
                yield update

        return _gen()

    async def get_final_response(self):
        return self._final


class StreamingAgent:
    """Generator stand-in that streams text-delta updates like a real MAF agent.

    run() is a plain method (not async def): the real Agent.run returns a
    ResponseStream synchronously for stream=True and an awaitable otherwise.
    Each streaming call yields a few text fragments (narration) before the
    final aggregated response, exercising the live-narration capture path.
    """

    def __init__(self, text: str, fragments: list[str]) -> None:
        self._text = text
        self._fragments = fragments
        self.calls = 0

    async def _blocking(self, prompt, session=None):
        self.calls += 1
        return SimpleNamespace(messages=[_assistant(self._text)])

    def run(self, prompt, session=None, stream=False):
        if not stream:
            return self._blocking(prompt, session)
        self.calls += 1
        updates = [
            SimpleNamespace(
                contents=[SimpleNamespace(type="text", text=fragment)],
                role="assistant",
            )
            for fragment in self._fragments
        ]
        final = SimpleNamespace(messages=[_assistant(self._text)])
        return _FakeResponseStream(updates, final)


async def _wait_for(predicate, timeout_s: float = 5.0) -> None:
    """Poll predicate until true or the (generous) timeout elapses."""
    elapsed = 0.0
    while not predicate():
        await asyncio.sleep(0.005)
        elapsed += 0.005
        if elapsed >= timeout_s:
            raise AssertionError("condition not reached before timeout")


def _make_runner(*, generator, max_total_seconds: float) -> tuple[TaskRunner, TaskState]:
    task = TaskState(task_id="t-1", session_id="s-1", run_id="r-1", message="do the work")
    store = AsyncMock()
    store.get = AsyncMock(return_value=None)
    store.set = AsyncMock()
    runner = TaskRunner(
        task,
        planner_agent=FakeAgent(PLAN_TEXT),
        generator_agent=generator,
        evaluator_agent=FakeAgent("all good\nVERDICT: PASS"),
        session_store=store,
        max_step_seconds=10,
        max_total_seconds=max_total_seconds,
    )
    return runner, task


class TaskRunnerTests(unittest.TestCase):
    def test_explicit_root_overrides_tag_without_reusing_default_commands(self):
        from project_profiles import resolve_project_resolution, resolve_verified_projects

        request = "Project root: /srv/workspaces/custom-app\n@audiobrain inspect documentation"
        result = resolve_project_resolution(request)
        self.assertEqual([profile.root for profile in result.profiles], ["/srv/workspaces/custom-app"])
        self.assertEqual(result.unresolved, [])
        self.assertNotIn("audiobrain/start.sh", result.profiles[0].validation_command)
        self.assertFalse(resolve_verified_projects(request, ["custom-app"]).profiles)
        self.assertTrue(resolve_verified_projects(request, [], ("/srv/workspaces/custom-app",)).profiles)

    def test_explicit_root_rejects_ambiguous_and_unbounded_paths(self):
        from project_profiles import explicit_project_root

        for request in ("Project root: /", "Project root: /srv/../etc", "Project root: /srv/one\nProject root: /srv/two"):
            with self.subTest(request=request):
                with self.assertRaises(ValueError):
                    explicit_project_root(request)
        self.assertEqual(explicit_project_root('Project root: "/srv/my project"'), "/srv/my project")

    def test_core_services_profile_resolves_tag_and_explicit_path(self):
        from project_profiles import resolve_project_profiles, resolve_verified_projects

        for request in ("@core-services update documentation", "read /opt/core-services/README.md"):
            profiles = resolve_project_profiles(request)
            self.assertEqual([profile.root for profile in profiles], ["/opt/core-services"])
            self.assertFalse(resolve_verified_projects(request, ["core-services"]).profiles)
            self.assertEqual(
                [profile.root for profile in resolve_verified_projects(request, [], ("/opt/core-services",)).profiles],
                ["/opt/core-services"],
            )

    def test_evaluator_receives_recorded_evidence_and_coverage_limits(self):
        captured = []

        class RecordingEvaluator(FakeAgent):
            async def run(self, prompt, session=None):
                captured.append(prompt)
                return await super().run(prompt, session=session)

        runner, task = _make_runner(generator=FakeAgent("did it"), max_total_seconds=3600)
        task.model = "chosen/model"
        task.project_scopes = ["/opt/core-services"]
        task.tool_activity = [{"step": 1, "tool": "read_file", "error": False}]
        runner.evaluator_agent = RecordingEvaluator("VERDICT: PARTIAL")
        asyncio.run(runner.run())
        self.assertEqual(len(captured), 1)
        self.assertIn('"model": "chosen/model"', captured[0])
        self.assertIn('"tool": "read_file"', captured[0])
        self.assertIn("not a complete host audit", captured[0])

    def test_retryable_tool_fails_step_after_retry_limit(self):
        # New policy (replaces pause-for-correction): a retryable tool error may
        # be retried, but on the TOOL_RETRY_LIMIT-th failure the step FAILS fast
        # (status failed, finish_reason step_failed) and fail_fast() stops the
        # task -- no 600s flail-and-timeout, no silent pause.
        from context_manager import context_manager

        class FailingAgent:
            calls = 0

            async def run(self, prompt, session=None):
                self.calls += 1
                if self.calls == 1:
                    # 3 retryable failures (no retryable:false, no SecurityViolation).
                    for _ in range(3):
                        await context_manager.hooks.dispatch("after_tool_call", {
                            "task_id": "t-1", "tool": "execute_command", "success": True,
                            "result": [{"type": "text", "text": '{"error":true,"message":"missing path"}'}],
                        })
                    # The 3rd failure sets step_fail_reason and cancels the step;
                    # this wait is interrupted by the cancel.
                    await asyncio.Event().wait()
                return SimpleNamespace(messages=[_assistant("done")])

        generator = FailingAgent()
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)

        async def scenario():
            running = asyncio.create_task(runner.run())
            await asyncio.wait_for(running, 5)

        with patch.dict(os.environ, {"HARNESS_STEP_STALL_SECONDS": "0"}):
            asyncio.run(scenario())
        self.assertEqual(task.status, FAILED)
        self.assertEqual(task.finish_reason, "step_failed")
        self.assertIn("retry limit", task.error)
        self.assertIn("execute_command", task.error)

    def test_nonretryable_tool_fails_step_immediately(self):
        # A non-retryable error (retryable:false, e.g. SecurityViolation /
        # command-not-found) fails the step on the FIRST failure -- no retries.
        from context_manager import context_manager

        class FailingAgent:
            calls = 0

            async def run(self, prompt, session=None):
                self.calls += 1
                if self.calls == 1:
                    await context_manager.hooks.dispatch("after_tool_call", {
                        "task_id": "t-1", "tool": "git_status", "success": True,
                        "result": [{"type": "text", "text": '{"error":true,"error_type":"SecurityViolation","retryable":false,"message":"Command not found or not executable: git"}'}],
                    })
                    await asyncio.Event().wait()
                return SimpleNamespace(messages=[_assistant("done")])

        generator = FailingAgent()
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)

        async def scenario():
            running = asyncio.create_task(runner.run())
            await asyncio.wait_for(running, 5)

        with patch.dict(os.environ, {"HARNESS_STEP_STALL_SECONDS": "0"}):
            asyncio.run(scenario())
        self.assertEqual(task.status, FAILED)
        self.assertEqual(task.finish_reason, "step_failed")
        self.assertIn("non-retryable", task.error)
        self.assertIn("git_status", task.error)

    def test_project_preflight_blocks_planner_until_confirmed(self):
        runner, task = _make_runner(generator=FakeAgent("done"), max_total_seconds=3600)

        async def preflight(state):
            return None if state.pending_user_input else "Confirm /opt/dev-projects/play-platform"

        runner.project_preflight_fn = preflight

        async def scenario():
            running = asyncio.create_task(runner.run())
            await _wait_for(lambda: task.status == PAUSED)
            self.assertEqual(runner.planner_agent.calls, 0)
            self.assertEqual(runner.generator_agent.calls, 0)
            runner.resume("@play-platform")
            await asyncio.wait_for(running, 2)

        asyncio.run(scenario())
        self.assertEqual(task.status, COMPLETED)

    def test_tool_failure_is_published_before_generator_finishes(self):
        from context_manager import context_manager

        class RecoveringAgent:
            async def run(self, prompt, session=None):
                await context_manager.hooks.dispatch("after_tool_call", {
                    "task_id": "another-task", "tool": "read_file",
                    "success": False, "error": "other task failure",
                })
                await context_manager.hooks.dispatch("after_tool_call", {
                    "task_id": "t-1", "tool": "execute_command", "success": True,
                    "result": [SimpleNamespace(
                        type="text", text='{"error":true,"message":"No such directory"}',
                    )],
                })
                test.assertIn("execute_command failed: No such directory", task.last_event)
                test.assertTrue(any("No such directory" in text for text in task.narration))
                saved = runner.session_store.set.call_args.args[1].state["_task"]
                test.assertIn("No such directory", saved["last_event"])
                test.assertFalse(any("other task failure" in text for text in task.history))
                return SimpleNamespace(messages=[_assistant("Corrected and completed.")])

        test = self
        runner, task = _make_runner(generator=RecoveringAgent(), max_total_seconds=3600)
        with patch.dict(os.environ, {"HARNESS_STEP_STALL_SECONDS": "0"}):
            asyncio.run(runner.run())
        self.assertEqual(task.status, COMPLETED)

    def test_mcp_content_wrapped_errors_are_detected(self):
        from pipeline import _tool_result_failed, _final_tool_error

        for payload in (
            [SimpleNamespace(type="text", text='{"error":true,"message":"bad path"}')],
            [{"type": "text", "text": '{"return_code":2,"stderr":"bad path"}'}],
        ):
            self.assertTrue(_tool_result_failed(payload))
            response = SimpleNamespace(messages=[_tool_result(payload)])
            self.assertIn("bad path", _final_tool_error(response))
        self.assertFalse(_tool_result_failed([
            SimpleNamespace(type="text", text='{"return_code":0,"stdout":"ok"}')
        ]))

    def test_tool_activity_records_error_type_for_failed_calls(self):
        """Rejected shell syntax must be countable as its own failure class.

        Activity entries carried only a boolean, so a correctable misuse
        (ValueError from the MCP shell-syntax guard) was indistinguishable
        from a real tool fault when measuring what runs actually fail on.
        """
        from pipeline import extract_tool_activity

        response = SimpleNamespace(messages=[
            SimpleNamespace(
                role="assistant",
                contents=[
                    _function_call("execute_command", "call-1"),
                    _function_call("read_file", "call-2"),
                ],
            ),
            SimpleNamespace(
                role="tool",
                contents=[
                    SimpleNamespace(
                        type="function_result",
                        call_id="call-1",
                        result=[SimpleNamespace(type="text", text=json.dumps({
                            "error": True,
                            "error_type": "ValueError",
                            "retryable": True,
                            "message": "Shell syntax is not supported by execute_command",
                        }))],
                    ),
                    SimpleNamespace(
                        type="function_result",
                        call_id="call-2",
                        result=[SimpleNamespace(
                            type="text", text='{"return_code":0,"stdout":"ok"}'
                        )],
                    ),
                ],
            ),
        ])

        activity = extract_tool_activity(response)

        self.assertEqual(
            [(c["tool"], c["error"], c.get("error_type")) for c in activity],
            [("execute_command", True, "ValueError"), ("read_file", False, None)],
        )

    def test_planner_timeout_has_actionable_nonempty_message(self):
        runner, _ = _make_runner(
            generator=FakeAgent("did it"), max_total_seconds=3600
        )

        async def run():
            with patch(
                "task_runner.run_planner_stage",
                new=AsyncMock(side_effect=TimeoutError()),
            ):
                await runner._run_planner()

        with self.assertRaisesRegex(
            TimeoutError,
            "Planner model call timed out after 120 seconds.*No plan was created",
        ):
            asyncio.run(run())

    def test_unrecovered_final_tool_error_fails_step(self):
        class ErrorAgent:
            calls = 0

            async def run(self, prompt, session=None):
                self.calls += 1
                return SimpleNamespace(messages=[
                    _tool_result({
                        "error": True,
                        "tool": "execute_command",
                        "message": "working directory does not exist",
                        "suggestion": "Use /opt paths and retry once.",
                    }),
                    _assistant("I could not run the command."),
                ])

        runner, task = _make_runner(generator=ErrorAgent(), max_total_seconds=3600)
        asyncio.run(runner.run())

        self.assertTrue(all(step["status"] == "failed" for step in task.step_results))
        self.assertIn("Final tool call failed", task.step_results[0]["error"])

    def test_failed_step_stops_the_run_fail_fast(self):
        # A failed step must stop the whole task by default: continuing
        # burned real time on runs whose step 1 already failed (every later
        # step builds on a broken premise) while the user had no abort
        # control. The plan has 2 steps; only step 1 may run.
        class FailingFirstAgent:
            calls = 0

            async def run(self, prompt, session=None):
                self.calls += 1
                return SimpleNamespace(messages=[
                    _tool_result({
                        "error": True,
                        "message": "working directory does not exist",
                    }),
                    _assistant("I could not proceed."),
                ])

        generator = FailingFirstAgent()
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        asyncio.run(runner.run())

        self.assertEqual(task.status, FAILED)
        self.assertEqual(task.finish_reason, "step_failed")
        # Only step 1 ran -- step 2 was never attempted.
        self.assertEqual(generator.calls, 1)
        self.assertEqual(len(task.step_results), 1)
        self.assertTrue(
            any("task stopped: step 1 failed" in event for event in task.history),
            task.history,
        )

    def test_fail_fast_can_be_disabled_via_env(self):
        # HARNESS_FAIL_FAST=0 restores the old continue-anyway behavior for
        # callers that want best-effort partials.
        class FailingFirstAgent:
            calls = 0

            async def run(self, prompt, session=None):
                self.calls += 1
                return SimpleNamespace(messages=[
                    _tool_result({"error": True, "message": "boom"}),
                    _assistant("I could not proceed."),
                ])

        generator = FailingFirstAgent()
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        with patch.dict(os.environ, {"HARNESS_FAIL_FAST": "0"}):
            asyncio.run(runner.run())

        # Both steps were attempted despite step 1 failing.
        self.assertEqual(generator.calls, 2)
        self.assertEqual(len(task.step_results), 2)

    def test_stalled_step_is_killed_before_the_wall_budget(self):
        # Regression: the absolute step budget (600s) only fired when the step
        # ran the full wall, so a hung generator burned all 600s before the
        # harness admitted anything -- and the outer caller then burned
        # ANOTHER full budget retrying the same scope. The liveness budget
        # (HARNESS_STEP_STALL_SECONDS) must kill a step that makes no tool
        # progress well before the wall, with a message that says it is a
        # timeout (not an outage) and tells the caller not to retry unchanged.
        class HungAgent:
            calls = 0

            async def run(self, prompt, session=None):
                self.calls += 1
                # Never returns on its own: simulates a hung/circling model.
                await asyncio.sleep(30)
                return SimpleNamespace(messages=[_assistant("late")])

        generator = HungAgent()
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        import time as _time

        with patch.dict(os.environ, {"HARNESS_STEP_STALL_SECONDS": "0.2"}):
            started = _time.monotonic()
            asyncio.run(runner.run())
            elapsed = _time.monotonic() - started

        self.assertEqual(task.status, FAILED)
        self.assertEqual(task.finish_reason, "step_failed")
        self.assertIn("TIMEOUT", task.error or "")
        self.assertIn("no tool progress", task.error or "")
        self.assertIn("Report this timeout to the user", task.error or "")
        # The stall budget (0.2s) plus the 5s watchdog poll must fire far
        # before the 10s wall budget in _make_runner.
        self.assertLess(elapsed, 9)
        self.assertEqual(generator.calls, 1)

    def test_tool_activity_cannot_bypass_absolute_step_timeout(self):
        from context_manager import context_manager

        class CirclingAgent:
            cancelled = False

            async def run(self, prompt, session=None):
                try:
                    while True:
                        await context_manager.hooks.dispatch("before_tool_call", {
                            "task_id": "t-1", "tool": "execute_command",
                        })
                        await asyncio.sleep(0.01)
                finally:
                    self.cancelled = True

        generator = CirclingAgent()
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        runner.max_step_seconds = 0.1

        async def run_bounded():
            await asyncio.wait_for(runner.run(), timeout=2)

        with patch.dict(os.environ, {"HARNESS_STEP_STALL_SECONDS": "30"}):
            asyncio.run(run_bounded())

        self.assertEqual(task.status, FAILED)
        self.assertIn("wall-time budget", task.error or "")
        self.assertTrue(generator.cancelled)
        self.assertEqual(len(task.step_results), 1)

    def test_streaming_generator_narration_is_captured_live(self):
        # The durable path lacked the "thinking out loud" stream normal chat
        # has: the generator ran as one blocking call and the card showed a
        # static step title for minutes. With streaming, each text fragment
        # must land on TaskState.narration (bounded, per-step) so the polling
        # endpoints and the chatbot card can show live progress.
        generator = StreamingAgent(
            "Summary of the docs.",
            fragments=["Reading the docs... ", "Found 3 relevant files. ", "Summarizing."],
        )
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        asyncio.run(runner.run())

        self.assertEqual(task.status, COMPLETED)
        # Narration fragments from the last step are retained (bounded).
        self.assertTrue(task.narration, "narration was not captured")
        self.assertTrue(
            any("Found 3 relevant files" in fragment for fragment in task.narration),
            task.narration,
        )

    def test_narration_is_cleared_between_steps(self):
        # Each step starts a fresh narration window so the card shows the
        # CURRENT step's thinking, not a stale transcript from a previous one.
        generator = StreamingAgent(
            "Done.",
            fragments=["step fragment"],
        )
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        # Capture narration after each step by wrapping _execute_step.
        seen: list[list[str]] = []
        original = runner._execute_step

        async def spy(plan, step, index):
            result = await original(plan, step, index)
            seen.append(list(task.narration))
            return result

        runner._execute_step = spy
        asyncio.run(runner.run())

        self.assertEqual(len(seen), 2)
        # Both steps captured their own fragments (not empty, not identical
        # stale carries -- each step's window was reset before running).
        self.assertTrue(all(seen), seen)

    def test_active_step_is_not_killed_by_the_stall_budget(self):
        # A genuinely working step (tool activity keeps arriving) must NOT be
        # cut short by the liveness budget, even when the window is tiny.
        from context_manager import context_manager

        class WorkingAgent:
            calls = 0

            async def run(self, prompt, session=None):
                self.calls += 1
                # Simulate tool activity by firing the context manager's
                # before_tool_call hook for this task, then finish quickly.
                await context_manager.hooks.dispatch("before_tool_call", {
                    "task_id": "t-1",
                    "tool": "read_file",
                })
                await asyncio.sleep(0.05)
                return SimpleNamespace(messages=[
                    _tool_result({"return_code": 0, "stdout": "ok", "stderr": ""}),
                    _assistant("done"),
                ])

        generator = WorkingAgent()
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        with patch.dict(os.environ, {"HARNESS_STEP_STALL_SECONDS": "0.1"}):
            asyncio.run(runner.run())

        self.assertEqual(task.status, COMPLETED)
        self.assertEqual(generator.calls, 2)  # both steps completed

    def test_successful_retry_after_tool_error_completes_step(self):
        class RecoveredAgent:
            calls = 0

            async def run(self, prompt, session=None):
                self.calls += 1
                return SimpleNamespace(messages=[
                    _tool_result({"error": True, "message": "bad path"}),
                    _tool_result({"return_code": 0, "stdout": "ok", "stderr": ""}),
                    _assistant("Corrected the path and completed the command."),
                ])

        runner, task = _make_runner(generator=RecoveredAgent(), max_total_seconds=3600)
        asyncio.run(runner.run())

        self.assertTrue(all(step["status"] == "completed" for step in task.step_results))

    def test_scoped_memory_is_injected_and_recorded_per_phase(self):
        captured_prompts: list[str] = []

        class RecordingAgent(FakeAgent):
            async def run(self, prompt, session=None):
                captured_prompts.append(prompt)
                return await super().run(prompt, session=session)

        queries: list[tuple[str, str]] = []

        async def query_memory(task, query, phase):
            queries.append((query, phase))
            return {
                "query_id": f"query-{phase}",
                "memories": [{
                    "memory_id": 42,
                    "content": "Use the project container for tests.",
                    "memory_type": "project-fact",
                    "scope_id": "/opt/project",
                    "source_revision": "abc123",
                }],
            }

        task = TaskState(
            task_id="t-memory",
            session_id="s-memory",
            run_id="r-memory",
            message="update /opt/project",
            project_scopes=["/opt/project"],
        )
        store = AsyncMock()
        store.get = AsyncMock(return_value=None)
        store.set = AsyncMock()
        runner = TaskRunner(
            task,
            planner_agent=RecordingAgent(PLAN_TEXT),
            generator_agent=RecordingAgent("did it"),
            evaluator_agent=FakeAgent("all good\nVERDICT: PASS"),
            session_store=store,
            memory_query_fn=query_memory,
            max_step_seconds=10,
            max_total_seconds=3600,
        )

        asyncio.run(runner.run())

        self.assertEqual([phase for _, phase in queries], ["planner", "step:1", "step:2"])
        self.assertTrue(all("Use the project container for tests." in prompt for prompt in captured_prompts))
        self.assertEqual([event["memory_ids"] for event in task.memory_events], [[42], [42], [42]])
        self.assertEqual(len(task.working_context["steps"]), 2)
        self.assertEqual(task.working_context["project_scopes"], ["/opt/project"])

    def test_project_profile_is_persisted_and_injected_into_stage_prompts(self):
        captured_prompts: list[str] = []

        class RecordingAgent(FakeAgent):
            async def run(self, prompt, session=None):
                captured_prompts.append(prompt)
                return await super().run(prompt, session=session)

        profile = {
            "project_id": "audiobrain",
            "root": "/opt/dev-projects/audiobrain",
            "architecture": "React/Vite build served by nginx",
            "runtime": "production-only nginx container",
            "toolchain_strategy": "docker-compose-build",
            "start_command": "/opt/dev-projects/audiobrain/start.sh",
            "validation_command": "/opt/dev-projects/audiobrain/start.sh",
            "instructions": ["/opt/dev-projects/audiobrain/AGENTS.md"],
            "notes": ["Do not run npm in the nginx runtime container."],
        }
        task = TaskState(
            task_id="t-profile",
            session_id="s-profile",
            run_id="r-profile",
            message="work on AudioBrain",
            project_scopes=["/opt/dev-projects/audiobrain"],
            project_profiles=[profile],
        )
        store = AsyncMock()
        store.get = AsyncMock(return_value=None)
        store.set = AsyncMock()
        runner = TaskRunner(
            task,
            planner_agent=RecordingAgent(PLAN_TEXT),
            generator_agent=RecordingAgent("did it"),
            evaluator_agent=FakeAgent("all good\nVERDICT: PASS"),
            session_store=store,
            max_step_seconds=10,
            max_total_seconds=3600,
        )

        asyncio.run(runner.run())

        self.assertTrue(all("Project profiles" in prompt for prompt in captured_prompts))
        self.assertTrue(all("production-only nginx" in prompt for prompt in captured_prompts))
        restored = TaskState.from_dict(task.to_dict())
        self.assertEqual(restored.project_profiles[0]["project_id"], "audiobrain")

    def test_memory_failure_is_recorded_but_does_not_fail_task(self):
        async def query_memory(task, query, phase):
            raise RuntimeError("memory offline")

        runner, task = _make_runner(generator=FakeAgent("did it"), max_total_seconds=3600)
        runner.memory_query_fn = query_memory

        asyncio.run(runner.run())

        self.assertEqual(task.status, COMPLETED)
        self.assertEqual(len(task.memory_events), 3)
        self.assertTrue(all(event["status"] == "error" for event in task.memory_events))
        self.assertTrue(any("memory retrieval planner failed" in event for event in task.history))

    def test_verdict_parser_accepts_markdown_emphasis(self):
        runner, _ = _make_runner(
            generator=FakeAgent("did it"), max_total_seconds=3600
        )

        verdict, summary = runner._parse_verdict(
            "All requirements are satisfied.\n**VERDICT: PASS**"
        )

        self.assertEqual(verdict, "PASS")
        self.assertIn("All requirements are satisfied", summary)

    def test_completes_within_budget(self):
        runner, task = _make_runner(generator=FakeAgent("did it"), max_total_seconds=3600)
        asyncio.run(runner.run())
        self.assertEqual(task.status, COMPLETED)
        self.assertEqual(task.verdict, "PASS")
        self.assertEqual(runner.generator_agent.calls, 2)  # both steps ran
        self.assertEqual(task.progress_pct, 100)
        self.assertIn("## Verification: PASS", task.response)

    def test_total_time_limit_stops_after_current_step(self):
        # deadline is already expired, so the task must stop after step 1.
        runner, task = _make_runner(generator=FakeAgent("did it"), max_total_seconds=0)
        asyncio.run(runner.run())
        self.assertEqual(task.status, FAILED)
        self.assertEqual(task.finish_reason, "timeout")
        self.assertIn("total time limit", task.error)
        self.assertEqual(runner.generator_agent.calls, 1)  # step 2 never started

    def test_pause_gates_next_step_until_resumed(self):
        # Pause the runner while it is inside step 1.
        def on_call(index: int) -> None:
            if index == 1:
                runner.pause()

        generator = FakeAgent("did it", side_effect=on_call)
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)

        async def scenario() -> None:
            runner_task = asyncio.create_task(runner.run())
            await _wait_for(lambda: len(task.step_results) >= 1 and task.status == PAUSED)
            # The run loop is parked at the pause gate: no step 2 yet.
            self.assertEqual(generator.calls, 1)
            self.assertEqual(task.current_step, 1)
            runner.resume()
            await runner_task

        asyncio.run(scenario())
        self.assertEqual(task.status, COMPLETED)
        self.assertEqual(generator.calls, 2)  # step 2 ran after resume

    def test_cancel_while_paused_does_not_complete(self):
        def on_call(index: int) -> None:
            if index == 1:
                runner.pause()

        generator = FakeAgent("did it", side_effect=on_call)
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)

        async def scenario() -> None:
            runner_task = asyncio.create_task(runner.run())
            await _wait_for(lambda: task.status == PAUSED)
            runner.cancel()
            await runner_task

        asyncio.run(scenario())
        self.assertEqual(task.status, CANCELLED)
        self.assertEqual(task.finish_reason, "cancelled")
        self.assertEqual(generator.calls, 1)  # step 2 never ran after cancel

    def test_resume_continues_without_replanning(self):
        """A paused task with a persisted plan skips the planner and runs only
        the steps that have no recorded result yet."""
        generator = FakeAgent("did it")
        planner = FakeAgent(PLAN_TEXT)
        task = TaskState(
            task_id="t-r",
            session_id="s-r",
            run_id="r-r",
            message="do the work",
            status=PAUSED,
            plan=[
                {"step": 1, "title": "First step", "detail": "first", "tools": []},
                {"step": 2, "title": "Second step", "detail": "second", "tools": []},
            ],
            plan_raw=PLAN_TEXT,
            total_steps=2,
            current_step=1,
            step_results=[
                {"step_number": 1, "title": "First step", "status": "completed"}
            ],
            progress_pct=50,
        )
        store = AsyncMock()
        store.get = AsyncMock(return_value=None)
        store.set = AsyncMock()
        runner = TaskRunner(
            task,
            planner_agent=planner,
            generator_agent=generator,
            evaluator_agent=FakeAgent("all good\nVERDICT: PASS"),
            session_store=store,
            max_step_seconds=10,
            max_total_seconds=3600,
        )
        asyncio.run(runner.run())
        self.assertEqual(planner.calls, 0)  # planner skipped on resume
        self.assertEqual(generator.calls, 1)  # only step 2 ran
        self.assertEqual(task.status, COMPLETED)
        self.assertEqual(len(task.step_results), 2)
        self.assertEqual(task.progress_pct, 100)

    def test_step_prompt_carries_most_of_prior_step_output_forward(self):
        # Regression: _build_step_prompt previously truncated a prior
        # completed step's output to 1000 chars before including it in the
        # next step's prompt. Observed live: a condensed-but-substantive
        # extraction step's real output was ~3000+ chars; the write-up step
        # only ever saw the first 1000, so it reported the extraction as
        # truncated/insufficient and produced no usable deliverable even
        # though the extraction itself was fine. STEP_OUTPUT_CONTEXT_CHARS
        # must be large enough that a step like this survives intact.
        long_output = "X" * 3000
        captured_prompts: list[str] = []

        class RecordingAgent:
            def __init__(self, responses: list[str]) -> None:
                self._responses = list(responses)
                self.calls = 0

            async def run(self, prompt, session=None):
                captured_prompts.append(prompt)
                text = self._responses[self.calls]
                self.calls += 1
                return SimpleNamespace(messages=[_assistant(text)])

        generator = RecordingAgent([long_output, "wrote the summary"])
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        asyncio.run(runner.run())

        self.assertEqual(task.status, COMPLETED)
        self.assertEqual(generator.calls, 2)
        step_2_prompt = captured_prompts[1]
        self.assertIn(long_output, step_2_prompt)

    def test_tool_activity_records_what_each_step_actually_did(self):
        # The generator's turn carries everything the run did (which tools
        # it invoked, how many, which failed), but it was previously
        # discarded until the final report -- the progress UI could only
        # show step titles and elapsed time. Each completed step must now
        # record its tool calls on TaskState.tool_activity (per-step, with
        # failure flags) and emit a summary history event, so the polling
        # endpoints and the chatbot's delegation card can show real work.
        # All calls succeed here: a failed tool call that fails the STEP
        # would now trip fail-fast (see the fail-fast tests) and stop the run
        # before step 2, which is not what this test is about.
        generator = ToolCallAgent(
            "Mapped the repository and docs.",
            calls=[
                ("list_directory", "call-1"),
                ("read_file", "call-2"),
                ("read_file", "call-3"),
            ],
            results=["ok", "ok", "ok"],
        )
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        asyncio.run(runner.run())

        self.assertEqual(task.status, COMPLETED)
        # Both plan steps ran with the same fake agent, so activity covers
        # both; filter to step 1 for the per-step shape.
        step_1_activity = [c for c in task.tool_activity if c["step"] == 1]
        self.assertEqual(
            [(c["tool"], c["error"]) for c in step_1_activity],
            [
                ("list_directory", False),
                ("read_file", False),
                ("read_file", False),
            ],
        )
        # The summary event must name the tools and their counts.
        self.assertTrue(
            any(
                "3 tool calls" in event and "read_file x2" in event
                for event in task.history
            ),
            task.history,
        )

    def test_step_status_lists_the_currently_running_step(self):
        # Regression: TaskState.step_status()'s "steps" list previously only
        # contained entries from step_results, which only gains an entry
        # once a step FINISHES. While step 2 of a 2-step plan is actively
        # running, current_step/total_steps already say "2 of 2", but the
        # "steps" list had only 1 entry (step 1, completed) -- step 2 had no
        # entry at all. The chatbot UI surfaced this directly as "Step 2/2"
        # captions with only one step shown, which is confusing progress
        # reporting (reported live). Every step in the plan must now appear:
        # completed/failed from step_results, "running" for the current
        # step, "pending" for the rest -- so mid-run polling always shows as
        # many step entries as the task's total_steps.
        task = TaskState(
            task_id="t-mid",
            session_id="s-mid",
            run_id="r-mid",
            message="do the work",
            status="running",
            plan=[
                {"step": 1, "title": "First step", "detail": "first", "tools": []},
                {"step": 2, "title": "Second step", "detail": "second", "tools": []},
            ],
            total_steps=2,
            current_step=2,
            step_results=[
                {"step_number": 1, "title": "First step", "status": "completed", "duration_s": 5.0}
            ],
        )

        status = task.step_status()

        self.assertEqual(len(status["steps"]), 2)
        self.assertEqual(status["steps"][0]["status"], "completed")
        self.assertEqual(status["steps"][1]["step"], 2)
        self.assertEqual(status["steps"][1]["title"], "Second step")
        self.assertEqual(status["steps"][1]["status"], "running")

    def test_step_flagged_truncated_when_generator_hits_output_limit(self):
        # Regression: a generator completion that gets cut off by
        # max_output_tokens (finish_reason == "length") previously left no
        # trace anywhere -- the step was recorded "completed" with text that
        # just stops mid-sentence, identical in shape to a normal finish.
        # Observed live: a detailed multi-section article summary hit the
        # output limit partway through its conclusion; nothing in the
        # harness itself flagged this, only the outer chat model noticed by
        # reading the dangling sentence and asked the user whether to
        # re-fetch. The step result must now say so explicitly.
        class TruncatedAgent:
            def __init__(self) -> None:
                self.calls = 0

            async def run(self, prompt, session=None):
                self.calls += 1
                return SimpleNamespace(
                    messages=[_assistant("This summary covers the main po")],
                    finish_reason="length",
                )

        generator = TruncatedAgent()
        runner, task = _make_runner(generator=generator, max_total_seconds=3600)
        asyncio.run(runner.run())

        self.assertEqual(task.status, COMPLETED)
        step_1 = task.step_results[0]
        self.assertTrue(step_1["truncated"])
        self.assertIn("HARNESS NOTICE", step_1["output"])
        self.assertIn("This summary covers the main po", step_1["output"])
        # step_status() must surface the flag too, not just the raw dict.
        status = task.step_status()
        self.assertTrue(status["steps"][0]["truncated"])

    def test_step_not_flagged_truncated_on_normal_finish(self):
        # Agents/fakes that don't set finish_reason at all (the common case
        # in these tests and presumably some real client versions) must not
        # be treated as truncated -- getattr(..., None) == "length" should
        # be False, not raise or default to true.
        runner, task = _make_runner(generator=FakeAgent("did it"), max_total_seconds=3600)
        asyncio.run(runner.run())

        for step_result in task.step_results:
            self.assertFalse(step_result["truncated"])


if __name__ == "__main__":
    unittest.main()
