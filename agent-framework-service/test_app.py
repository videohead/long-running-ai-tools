import asyncio
import json
import os
import unittest
from types import SimpleNamespace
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
import project_profiles as profiles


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
    async def test_task_status_exposes_owner_and_pending_input_for_edge_authz(self):
        task = service.TaskState(
            task_id="owned-task",
            session_id="owned-session",
            run_id="owned-run",
            message="work",
            subject_id="user@example.com",
            pending_user_input="Which project?",
        )
        with patch.object(
            service.task_registry,
            "get",
            return_value=SimpleNamespace(task=task),
        ):
            response = await service.get_task_status("owned-task")

        self.assertEqual(response.subject_id, "user@example.com")
        self.assertEqual(response.pending_user_input, "Which project?")

    async def test_project_preflight_uses_mcp_inventory_before_model_work(self):
        task = service.TaskState(task_id="preflight", session_id="session", run_id="run",
                                 message="Build @playplatform under /opt/wrong")
        inventory = '[{"name":"play-platform","type":"directory","is_symlink":false}]'
        with patch.object(service.mcp_tool, "call_tool", new=AsyncMock(return_value=inventory)) as call:
            self.assertIsNone(await service._project_preflight(task))
        call.assert_awaited_once_with("list_directory", path="/opt/dev-projects")
        self.assertEqual(task.project_scopes, ["/opt/dev-projects/play-platform"])
        task.pending_user_input = "@unknown"
        with patch.object(service.mcp_tool, "call_tool", new=AsyncMock(return_value=inventory)):
            self.assertIn("Confirm the project", await service._project_preflight(task))

    def test_verified_projects_resolve_only_inventory_backed_roots(self):
        inventory = ["play-platform", "audiobrain", "new-project", "../outside"]
        for request in ("Build @playplatform at /opt/wrong", "Build @play-platform"):
            result = profiles.resolve_verified_projects(request, inventory)
            self.assertEqual([profile.root for profile in result.profiles], ["/opt/dev-projects/play-platform"])
            self.assertEqual(result.unresolved, [])
        result = profiles.resolve_verified_projects("Build @new-project", inventory)
        self.assertEqual(result.profiles[0].root, "/opt/dev-projects/new-project")
        result = profiles.resolve_verified_projects("Build @play", inventory)
        self.assertEqual(result.profiles, [])
        self.assertEqual(result.unresolved[0].suggestions, ("play-platform",))
        result = profiles.resolve_verified_projects("Build @songbrain", inventory)
        self.assertEqual(result.profiles, [])
        self.assertTrue(result.unresolved)

    async def test_explicit_root_preflight_checks_selected_directory_only(self):
        for root in ("/srv/custom-project", "/opt/dev-projects/custom-project"):
            task = service.TaskState(task_id="root", session_id="root", run_id="root", message=f"Project root: {root}\nUpdate docs")
            with patch.object(service.mcp_tool, "call_tool", new=AsyncMock(return_value="[]")) as call:
                self.assertIsNone(await service._project_preflight(task))
                call.assert_awaited_once_with("list_directory", path=root)
            self.assertEqual(task.project_scopes, [root])
        with patch.object(service.mcp_tool, "call_tool", new=AsyncMock(side_effect=PermissionError("denied"))):
            self.assertIn("Project discovery failed", await service._project_preflight(task))

    def test_command_context_instructions_distinguish_host_and_container_paths(self):
        from pipeline import GENERATOR_CONFIG

        self.assertIn("host-mapped automatically", GENERATOR_CONFIG.system_prompt)
        self.assertIn("Never scan from / ", GENERATOR_CONFIG.system_prompt)
        self.assertIn("find . -maxdepth 1 -mindepth 1 -type d", GENERATOR_CONFIG.system_prompt)
        self.assertIn("confirm an uncertain match before editing", GENERATOR_CONFIG.system_prompt)
        self.assertIn("translated automatically", service.INSTRUCTIONS)
        self.assertIn("verify with list_directory", service.INSTRUCTIONS)
        self.assertIn("Never scan from / with find", service.INSTRUCTIONS)
        self.assertIn("partial_success", service.INSTRUCTIONS)
        self.assertIn("command paths belong to the target container", service.INSTRUCTIONS)
        self.assertIn("paths belong to the Docker daemon's host", service.INSTRUCTIONS)

    def test_mcp_json_list_ignores_structured_content_duplicate(self):
        """An MCP result carries the text payload AND a structuredContent copy.

        Concatenating both yielded 'Extra data' and paused every run that
        mentioned /opt/dev-projects before any work began.
        """
        listing = [
            {"name": "play-platform", "type": "directory", "is_symlink": False},
            {"name": "audiobrain", "type": "directory", "is_symlink": False},
        ]
        payload = json.dumps(listing)

        class _Content:
            def __init__(self, text):
                self.text = text

        raw = [_Content(payload), _Content(json.dumps({"result": payload}))]

        self.assertEqual(service._mcp_json_list(raw), listing)
        # Structured-content item alone must also resolve.
        self.assertEqual(
            service._mcp_json_list([_Content(json.dumps({"result": payload}))]),
            listing,
        )

    def test_mcp_json_list_rejects_non_list_payloads(self):
        class _Content:
            def __init__(self, text):
                self.text = text

        with self.assertRaises(ValueError):
            service._mcp_json_list([_Content("not json at all")])

    def test_project_discovery_failure_message_includes_reason(self):
        task = service.TaskState(
            task_id="t1",
            session_id="s1",
            run_id="r1",
            message="Build out /opt/dev-projects/play-platform from its docs",
        )

        async def _run():
            with patch.object(
                service.mcp_tool,
                "call_tool",
                AsyncMock(return_value=[{"text": "not json at all"}]),
            ):
                return await service._project_preflight(task)

        message = asyncio.run(_run())
        self.assertIsNotNone(message)
        self.assertIn("Project discovery failed", message)
        self.assertIn("Resume with the exact project path", message)

    def test_project_preflight_accepts_structured_content_duplicate(self):
        listing = json.dumps(
            [{"name": "play-platform", "type": "directory", "is_symlink": False}]
        )
        task = service.TaskState(
            task_id="t2",
            session_id="s2",
            run_id="r2",
            message="Build out /opt/dev-projects/play-platform from its docs",
        )

        async def _run():
            with patch.object(
                service.mcp_tool,
                "call_tool",
                AsyncMock(
                    return_value=[
                        {"text": listing},
                        {"text": json.dumps({"result": listing})},
                    ]
                ),
            ):
                return await service._project_preflight(task)

        self.assertIsNone(asyncio.run(_run()))
        self.assertEqual(task.project_scopes, ["/opt/dev-projects/play-platform"])

    def test_project_scopes_extract_canonical_roots_without_trailing_text(self):
        scopes = service._project_scopes(
            "Work on /opt/dev-projects/videobrain and /opt/core-services/chatbot. "
            "Do not treat this sentence as part of either path."
        )

        self.assertEqual(
            scopes,
            ["/opt/dev-projects/videobrain", "/opt/core-services/chatbot"],
        )

    def test_project_profile_alias_resolves_stable_identity_and_root(self):
        profiles = service.resolve_project_profiles("Please work on AudioBrain today")

        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0].project_id, "audiobrain")
        self.assertEqual(profiles[0].root, "/opt/dev-projects/audiobrain")
        self.assertEqual(profiles[0].toolchain_strategy, "docker-compose-build")
        self.assertIn("production-only nginx", profiles[0].runtime)

    def test_project_profile_tag_resolves_stable_identity(self):
        profiles = service.resolve_project_profiles(
            "/durable Audit @audiobrain documentation and deployment guidance."
        )

        self.assertEqual([profile.project_id for profile in profiles], ["audiobrain"])
        self.assertEqual(profiles[0].root, "/opt/dev-projects/audiobrain")

    def test_little_games_tag_alias_and_gamebrain_resolve_stable_identity(self):
        tagged = service.resolve_project_profiles("@little-games audit the menu page")
        self.assertEqual([profile.project_id for profile in tagged], ["little-games"])
        self.assertEqual(tagged[0].root, "/opt/dev-projects/little-games")
        self.assertEqual(tagged[0].validation_command, "/opt/dev-projects/little-games/manage smoke")

        alias = service.resolve_project_profiles("work on gamebrain this week")
        self.assertEqual([profile.project_id for profile in alias], ["little-games"])

    def test_play_platform_tag_resolves_specification_profile(self):
        profiles = service.resolve_project_profiles(
            "@play-platform review the versioned contracts before edits."
        )

        self.assertEqual([profile.project_id for profile in profiles], ["play-platform"])
        self.assertEqual(profiles[0].root, "/opt/dev-projects/play-platform")
        self.assertIn("/opt/dev-projects/play-platform/AGENTS.md", profiles[0].instructions)
        self.assertEqual(profiles[0].toolchain_strategy, "discover-from-project-instructions")

    def test_playplatform_alias_uses_canonical_root_despite_guessed_path(self):
        for message in (
            "Explore /opt/playplatform and read its instructions",
            "Build @playplatform",
            "Find the playplatform project under /opt",
        ):
            resolution = profiles.resolve_project_resolution(message)
            self.assertEqual([profile.root for profile in resolution.profiles],
                             ["/opt/dev-projects/play-platform"])
            self.assertEqual(resolution.unresolved, [])

            prompt = profiles.profiles_to_prompt([profile.to_dict() for profile in resolution.profiles])
            self.assertIn("Project tags resolve to registered roots", prompt)
            self.assertIn("do not search all of /opt", prompt)
            self.assertIn("Root as working_dir", prompt)

    def test_unknown_project_token_is_flagged_with_suggestions(self):
        resolution = profiles.resolve_project_resolution(
            "Locate the playprojects project under /opt and inventory its instructions"
        )

        self.assertEqual(resolution.profiles, [])
        self.assertEqual([item.token for item in resolution.unresolved], ["playprojects"])
        self.assertIn("play-platform", resolution.unresolved[0].suggestions)

        prompt = profiles.profiles_to_prompt(
            [profile.to_dict() for profile in resolution.profiles],
            resolution.unresolved,
        )
        self.assertIn("Unresolved project references", prompt)
        self.assertIn("Do NOT invent a filesystem path", prompt)
        self.assertIn("@play-platform", prompt)

    def test_resolved_project_tokens_are_not_flagged_unresolved(self):
        for message in (
            "Audit @audiobrain documentation",
            "work on gamebrain menu",
            "@play-platform review the contracts",
            "Inspect /opt/dev-projects/new-fast-project",
        ):
            resolution = profiles.resolve_project_resolution(message)
            self.assertTrue(resolution.profiles, message)
            self.assertEqual(resolution.unresolved, [], message)

    def test_profiles_prompt_unchanged_without_unresolved(self):
        self.assertEqual(profiles.profiles_to_prompt([], []), "")
        prompt = profiles.profiles_to_prompt([{"project_id": "audiobrain", "root": "/opt/dev-projects/audiobrain"}])
        self.assertIn("### audiobrain", prompt)
        self.assertNotIn("Unresolved project references", prompt)

    def test_unknown_explicit_project_path_gets_conservative_profile(self):
        profiles = service.resolve_project_profiles(
            "Inspect /opt/dev-projects/new-fast-project before changing it."
        )

        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0].project_id, "new-fast-project")
        self.assertEqual(profiles[0].root, "/opt/dev-projects/new-fast-project")
        self.assertEqual(
            profiles[0].toolchain_strategy,
            "discover-from-project-instructions",
        )
        self.assertIn("verify", profiles[0].notes[0].lower())

    async def test_task_memory_query_uses_subject_scopes_and_freshness(self):
        task = service.TaskState(
            task_id="task-a",
            session_id="inner-session",
            run_id="run-a",
            message="work on project",
            subject_id="user-a",
            chat_id="chat-a",
            project_scopes=["/opt/dev-projects/videobrain"],
            project_profiles=[{"project_id": "videobrain"}],
        )
        response = {"query_id": "query-a", "memories": []}
        with patch.object(
            service.memory_client,
            "query_with_metadata",
            new=AsyncMock(return_value=response),
        ) as query:
            result = await service._query_task_memory(task, "find context", "planner")

        self.assertEqual(result, response)
        kwargs = query.await_args.kwargs
        self.assertEqual(kwargs["subject_id"], "user-a")
        self.assertIn(
            {"type": "project", "id": "/opt/dev-projects/videobrain"},
            kwargs["scopes"],
        )
        self.assertIn({"type": "project", "id": "videobrain"}, kwargs["scopes"])
        self.assertIn({"type": "session", "id": "chat-a"}, kwargs["scopes"])
        self.assertEqual(kwargs["max_age_days"], service.TASK_MEMORY_MAX_AGE_DAYS)
        self.assertEqual(kwargs["min_similarity"], service.TASK_MEMORY_MIN_SIMILARITY)

    async def test_completion_memory_requires_pass_and_expires(self):
        task = service.TaskState(
            task_id="task-a",
            session_id="inner-session",
            run_id="run-a",
            message="work on project",
            subject_id="user-a",
            chat_id="chat-a",
            project_scopes=["/opt/dev-projects/videobrain"],
            project_profiles=[{"project_id": "videobrain"}],
            verdict="FAIL",
        )
        with patch.object(service.memory_client, "store", new=AsyncMock()) as store:
            result = await service._store_task_completion_memory(task)
        self.assertIsNone(result)
        store.assert_not_awaited()

        task.verdict = "PASS"
        task.verdict_summary = "Verified build and route."
        task.working_context = {
            "steps": [{"step": 1, "title": "Build", "status": "completed", "summary": "passed"}]
        }
        with patch.object(
            service.memory_client,
            "store",
            new=AsyncMock(return_value={"memory_id": 9}),
        ) as store:
            result = await service._store_task_completion_memory(task)

        self.assertEqual(result["memory_id"], 9)
        kwargs = store.await_args.kwargs
        self.assertEqual(kwargs["scope_type"], "project")
        self.assertEqual(kwargs["scope_id"], "videobrain")
        self.assertEqual(kwargs["memory_type"], "task-summary")
        self.assertIsNotNone(kwargs["expires_at"])

    async def test_purge_memory_forwards_dry_run_and_scope(self):
        request = service.MemoryPurgeRequest(
            subject_id="user-a",
            scope_type="project",
            scope_id="/opt/dev-projects/videobrain",
            expired_only=True,
        )
        expected = {"dry_run": True, "matched_count": 2, "deleted_count": 0}
        with patch.object(
            service.memory_client,
            "purge",
            new=AsyncMock(return_value=expected),
        ) as purge:
            result = await service.purge_memory(request)

        self.assertEqual(result, expected)
        self.assertTrue(purge.await_args.kwargs["dry_run"])
        self.assertEqual(
            purge.await_args.kwargs["scope_id"],
            "/opt/dev-projects/videobrain",
        )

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

    async def test_invocation_limit_fallback_is_not_a_completed_run(self):
        # The library's inner-budget fallback arrives as non-empty text with
        # finish_reason == "stop" and no open todos, which satisfied every
        # completion condition before it was classified explicitly.
        _, session, agent, _ = await self.make_run(complete_on_second=True)
        result = AgentResponse(
            messages=[
                Message(
                    role="assistant",
                    contents=[service.INVOCATION_LIMIT_FALLBACK_TEXT],
                )
            ],
            finish_reason="stop",
        )
        outcome = await service.run_outcome(result, session, agent)
        self.assertEqual(outcome["status"], "incomplete")
        self.assertEqual(outcome["finish_reason"], "invocation_limit")
        self.assertIn("roundtrip tool-call budget", outcome["response"])
        self.assertIn(
            str(service.HARNESS_MAX_FUNCTION_ITERATIONS), outcome["response"]
        )
        # The fallback sentence is not a finding and must not be echoed back
        # as though it were the agent's own note.
        self.assertNotIn("Function invocation limit reached", outcome["response"])

    def test_invocation_limit_text_matches_only_the_fallback(self):
        self.assertTrue(
            service.is_invocation_limit_text(service.INVOCATION_LIMIT_FALLBACK_TEXT)
        )
        self.assertTrue(
            service.is_invocation_limit_text(
                f"\n  {service.INVOCATION_LIMIT_FALLBACK_TEXT}  \n"
            )
        )
        self.assertFalse(service.is_invocation_limit_text(""))
        self.assertFalse(service.is_invocation_limit_text(None))
        self.assertFalse(service.is_invocation_limit_text("Validated changes."))

    async def test_loop_stops_when_inner_budget_is_exhausted(self):
        # Stopping the loop here is what prevents the fallback sentence from
        # being replayed as the next iteration's "Progress so far" context.
        calls: list[int] = []

        async def always_continue(**kwargs):
            calls.append(1)
            return True

        guarded = service.stop_on_invocation_limit(always_continue)
        exhausted = AgentResponse(
            messages=[
                Message(
                    role="assistant",
                    contents=[service.INVOCATION_LIMIT_FALLBACK_TEXT],
                )
            ],
            finish_reason="stop",
        )
        self.assertFalse(await guarded(last_result=exhausted))
        self.assertEqual(calls, [])

        healthy = AgentResponse(
            messages=[Message(role="assistant", contents=["real work"])],
            finish_reason="stop",
        )
        self.assertTrue(await guarded(last_result=healthy))
        self.assertEqual(calls, [1])

    def test_build_client_pins_the_inner_tool_call_budget(self):
        # Without this the ceiling silently falls back to the library default,
        # which can move on a version bump.
        client = service.build_client("test-model")
        config = client.function_invocation_configuration
        self.assertEqual(
            config["max_iterations"], service.HARNESS_MAX_FUNCTION_ITERATIONS
        )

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
