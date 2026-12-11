"""Regression tests for the long-running TaskRunner.

These cover the pause/resume gate and the total-time budget, both of which the
runner advertised but did not previously enforce, plus a happy-path completion.
"""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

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


if __name__ == "__main__":
    unittest.main()
