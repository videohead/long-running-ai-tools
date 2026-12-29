"""Unit tests for agent-api-edge. Run with the test-utilities image or:

    docker compose --profile test run --rm test

Tests use FastAPI TestClient with the auth service and Agent Framework
stubbed via httpx transport mocking, so no live services are required.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

import main


def _make_client() -> TestClient:
    return TestClient(main.app)


class FakeAuth:
    """Stands in for the auth service /api/users/me."""

    def __init__(self, status: int = 200, body: dict | None = None):
        self.status = status
        self.body = body if body is not None else {"email": "user@example.com", "id": "7"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            return httpx.Response(401, json={"detail": "not authenticated"})
        return httpx.Response(self.status, json=self.body)


class FakeMAF:
    """Stands in for Agent Framework /tasks and friends."""

    def __init__(self, submitted_status: str = "completed"):
        self.requests: list[httpx.Request] = []
        self.states: dict[str, dict] = {}
        self.submitted_status = submitted_status

    def seed_session(self, session_id: str, subject_id: str = "user@example.com", **fields):
        self.states[session_id] = {
            "task_id": "t1",
            "session_id": session_id,
            "subject_id": subject_id,
            "status": "running",
            "response": "",
            "last_event": "working",
            **fields,
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/v1/models" and request.method == "GET":
            bearer = request.headers.get("authorization", "")
            if bearer == "Bearer litellm-external-key":
                return httpx.Response(200, json={"data": [{"id": "local/test-model"}]})
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {
                            "id": "local/test-model",
                            "object": "model",
                            "owned_by": "litellm",
                        }
                    ],
                },
            )
        if path == "/v1/chat/completions" and request.method == "POST":
            body = json.loads(request.content)
            if body.get("stream"):
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    content=(
                        b'data: {"choices":[{"delta":{"content":"proxied"}}]}\n\n'
                        b"data: [DONE]\n\n"
                    ),
                )
            return httpx.Response(
                200,
                json={
                    "id": "native-chat",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "native reply"}
                        }
                    ],
                },
            )
        if path == "/tasks" and request.method == "POST":
            body = json.loads(request.content)
            state = {
                "task_id": "t1",
                "session_id": body["session_id"],
                "subject_id": body["subject_id"],
                "status": self.submitted_status,
                "response": "Evidence-backed final report.",
                "tokens_used": 42,
                "last_event": "completed",
            }
            self.states[body["session_id"]] = state
            return httpx.Response(
                202,
                json={
                    "task_id": "t1",
                    "session_id": body["session_id"],
                    "status": "pending",
                },
            )
        if path.startswith("/tasks/session/") and path.endswith("/resume"):
            session_id = path.split("/")[3]
            if session_id not in self.states:
                return httpx.Response(404, json={"detail": "not found"})
            self.states[session_id].update(
                status="completed",
                response="Resumed with evidence-backed final report.",
            )
            return httpx.Response(200, json={"task_id": "t1", "status": "running"})
        if path.endswith("/resume") and request.method == "POST":
            task_id = path.split("/")[2]
            state = next(
                (item for item in self.states.values() if item["task_id"] == task_id),
                None,
            )
            if state is None:
                return httpx.Response(404, json={"detail": "not found"})
            state.update(
                status="completed",
                response="Live paused task resumed successfully.",
            )
            return httpx.Response(200, json={"task_id": task_id, "status": "running"})
        if path.startswith("/tasks/session/"):
            session_id = path.rsplit("/", 1)[-1]
            state = self.states.get(session_id)
            return (
                httpx.Response(200, json=state)
                if state
                else httpx.Response(404, json={"detail": "not found"})
            )
        if path.startswith("/tasks/") and request.method == "GET":
            task_id = path.rsplit("/", 1)[-1]
            state = next(
                (state for state in self.states.values() if state["task_id"] == task_id),
                None,
            )
            return (
                httpx.Response(200, json=state)
                if state
                else httpx.Response(404, json={"detail": "not found"})
            )
        if path.startswith("/tasks/") and path.endswith("/cancel"):
            return httpx.Response(200, json={"status": "cancelling"})
        if path.startswith("/runs/") and path.endswith("/progress"):
            return httpx.Response(200, json={"active": True})
        if path == "/project-profiles":
            return httpx.Response(200, json=[{"tag": "@audiobrain"}])
        return httpx.Response(404, json={"detail": "not found"})


def _patched(auth: FakeAuth, maf: FakeMAF):
    transport = httpx.MockTransport(
        lambda request: auth.handler(request)
        if "users/me" in request.url.path
        else maf.handler(request)
    )
    return patch.object(main, "_client", httpx.AsyncClient(transport=transport))


HEADERS = {"Authorization": "Bearer test-token"}


def test_health_no_auth():
    with _make_client() as client:
        res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["service"] == "agent-api-edge"


def test_submit_requires_token():
    with _make_client() as client:
        res = client.post("/tasks", json={"message": "hi", "caller": "test"})
    assert res.status_code == 401


def test_submit_rejects_bad_token():
    auth = FakeAuth(status=401)
    maf = FakeMAF()
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.post("/tasks", json={"message": "hi", "caller": "test"}, headers=HEADERS)
    assert res.status_code == 401
    assert not maf.requests


def test_submit_success_sets_derived_identity():
    auth = FakeAuth()
    maf = FakeMAF()
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.post(
                "/tasks",
                json={"message": "build it", "caller": "songbrain", "session_id": "sb-1"},
                headers=HEADERS,
            )
    assert res.status_code == 202
    body = res.json()
    assert body["caller"] == "songbrain"
    assert body["session_id"] == "sb-1"
    submitted = next(
        request for request in maf.requests
        if request.method == "POST" and request.url.path == "/tasks"
    )
    sent = json.loads(submitted.content)
    # Identity comes from the token, never from the request body.
    assert sent["subject_id"] == "7"
    assert sent["chat_id"] == "sb-1"
    assert submitted.headers.get("x-agent-api-caller") == "songbrain"


def test_submit_rejects_unsafe_session_id():
    auth = FakeAuth()
    maf = FakeMAF()
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.post(
                "/tasks",
                json={"message": "hi", "caller": "test", "session_id": "../etc/passwd"},
                headers=HEADERS,
            )
    assert res.status_code == 400
    assert not maf.requests


def test_local_context_is_bounded_and_appended():
    auth = FakeAuth()
    maf = FakeMAF()
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.post(
                "/tasks",
                json={
                    "message": "fix the graph",
                    "caller": "audiobrain",
                    "local_context": "selected node: Oscillator1",
                },
                headers=HEADERS,
            )
    assert res.status_code == 202
    submitted = next(
        request for request in maf.requests
        if request.method == "POST" and request.url.path == "/tasks"
    )
    sent = json.loads(submitted.content)
    assert "fix the graph" in sent["message"]
    assert "<client_context>" in sent["message"]
    assert "selected node: Oscillator1" in sent["message"]


def test_status_passthrough():
    auth = FakeAuth()
    maf = FakeMAF()
    maf.seed_session("sb-1")
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.get("/tasks/session/sb-1", headers=HEADERS)
    assert res.status_code == 200
    assert res.json()["status"] == "running"


def test_progress_passthrough():
    auth = FakeAuth()
    maf = FakeMAF()
    maf.seed_session("sb-1")
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.get("/runs/sb-1/progress", headers=HEADERS)
    assert res.status_code == 200
    assert res.json()["active"] is True


def test_project_profiles_passthrough():
    auth = FakeAuth()
    maf = FakeMAF()
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.get("/project-profiles", headers=HEADERS)
    assert res.status_code == 200
    assert res.json() == [{"tag": "@audiobrain"}]


def test_auth_service_unavailable_is_503():
    class DeadAuth:
        def handler(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

    maf = FakeMAF()
    transport = httpx.MockTransport(DeadAuth().handler)
    with patch.object(main, "_client", httpx.AsyncClient(transport=transport)):
        with _make_client() as client:
            res = client.post("/tasks", json={"message": "hi", "caller": "test"}, headers=HEADERS)
    assert res.status_code == 503


def test_static_api_key_bypasses_auth_service_and_has_derived_identity():
    key = "static-key-" + "x" * 32
    auth = FakeAuth(status=503)
    maf = FakeMAF()
    with patch.object(main, "STATIC_API_KEYS", (key,)), _patched(auth, maf):
        with _make_client() as client:
            res = client.post(
                "/tasks",
                json={"message": "build it", "caller": "copilot", "session_id": "cp-1"},
                headers={"Authorization": f"Bearer {key}"},
            )
    assert res.status_code == 202
    sent = json.loads(maf.requests[-1].content)
    assert sent["subject_id"].startswith("api-key:")
    assert not any("users/me" in request.url.path for request in maf.requests)


def test_litellm_bearer_key_is_valid_external_authentication():
    auth = FakeAuth(status=401)
    maf = FakeMAF()
    with patch.object(main, "LITELLM_API_KEY", "internal-key"), _patched(auth, maf):
        with _make_client() as client:
            res = client.get(
                "/v1/models",
                headers={"Authorization": "Bearer litellm-external-key"},
            )
    assert res.status_code == 200
    assert res.json()["data"][0]["id"] == "core-services-agent"
    submissions = [
        request
        for request in maf.requests
        if request.url.path == "/v1/models"
        and request.headers.get("authorization") == "Bearer litellm-external-key"
    ]
    assert submissions


def test_task_status_rejects_another_owner():
    auth = FakeAuth()
    maf = FakeMAF()
    maf.seed_session("private-1", subject_id="other@example.com")
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.get("/tasks/session/private-1", headers=HEADERS)
    assert res.status_code == 404


def test_cancel_rejects_another_owner():
    auth = FakeAuth()
    maf = FakeMAF()
    maf.seed_session("private-1", subject_id="other@example.com")
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.post("/tasks/t1/cancel", headers=HEADERS)
    assert res.status_code == 404
    assert not any(
        request.method == "POST" and request.url.path.endswith("/cancel")
        for request in maf.requests
    )


def test_openai_models_use_common_authentication():
    key = "static-key-" + "x" * 32
    with patch.object(main, "STATIC_API_KEYS", (key,)):
        with _make_client() as client:
            res = client.get(
                "/v1/models", headers={"Authorization": f"Bearer {key}"}
            )
    assert res.status_code == 200
    assert res.json()["data"][0]["id"] == "core-services-agent"


def test_openai_models_include_native_litellm_inventory():
    auth = FakeAuth()
    maf = FakeMAF()
    with patch.object(main, "LITELLM_API_KEY", "internal-key"), _patched(auth, maf):
        with _make_client() as client:
            res = client.get("/v1/models", headers=HEADERS)
    assert res.status_code == 200
    assert [item["id"] for item in res.json()["data"]] == [
        "core-services-agent",
        "local/test-model",
    ]
    inventory_request = next(
        request for request in maf.requests if request.url.path == "/v1/models"
    )
    assert inventory_request.headers["authorization"] == "Bearer internal-key"


def test_openai_native_model_proxies_with_edge_identity_attribution():
    auth = FakeAuth()
    maf = FakeMAF()
    with patch.object(main, "LITELLM_API_KEY", "internal-key"), _patched(auth, maf):
        with _make_client() as client:
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "local/test-model",
                    "messages": [{"role": "user", "content": "hello"}],
                    "tools": [{"type": "function", "function": {"name": "local_tool"}}],
                    "user": "untrusted-user",
                },
                headers=HEADERS,
            )
    assert res.status_code == 200
    assert res.json()["choices"][0]["message"]["content"] == "native reply"
    request = next(
        item for item in maf.requests if item.url.path == "/v1/chat/completions"
    )
    body = json.loads(request.content)
    assert body["tools"][0]["function"]["name"] == "local_tool"
    assert body["user"] == "7"
    assert body["metadata"]["core_services_subject"] == "7"
    assert body["metadata"]["core_services_auth_source"] == "chatbot-auth"


def test_openai_native_model_streams_through_edge():
    auth = FakeAuth()
    maf = FakeMAF()
    with patch.object(main, "LITELLM_API_KEY", "internal-key"), _patched(auth, maf):
        with _make_client() as client:
            with client.stream(
                "POST",
                "/v1/chat/completions",
                json={
                    "model": "local/test-model",
                    "stream": True,
                    "messages": [{"role": "user", "content": "hello"}],
                },
                headers=HEADERS,
            ) as response:
                body = b"".join(response.iter_bytes()).decode()
    assert response.status_code == 200
    assert '"content":"proxied"' in body
    assert body.endswith("data: [DONE]\n\n")


def test_openai_completion_submits_owned_durable_task():
    auth = FakeAuth()
    maf = FakeMAF()
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "core-services-agent",
                    "session_id": "owui-1",
                    "messages": [{"role": "user", "content": "update @core-services"}],
                },
                headers=HEADERS,
            )
    assert res.status_code == 200
    assert res.headers["x-agent-session-id"] == "owui-1"
    assert res.json()["choices"][0]["message"]["content"].startswith("Evidence-backed")
    submitted = next(
        request for request in maf.requests
        if request.method == "POST" and request.url.path == "/tasks"
    )
    assert json.loads(submitted.content)["subject_id"] == "7"


def test_openai_completion_resumes_paused_task():
    auth = FakeAuth()
    maf = FakeMAF()
    maf.seed_session(
        "owui-paused",
        status="paused",
        pending_user_input="Which project should I update?",
    )
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "core-services-agent",
                    "session_id": "owui-paused",
                    "messages": [{"role": "user", "content": "@core-services"}],
                },
                headers=HEADERS,
            )
    assert res.status_code == 200
    assert res.json()["choices"][0]["message"]["content"].startswith("Resumed")
    resume_requests = [
        request for request in maf.requests if request.url.path.endswith("/resume")
    ]
    assert len(resume_requests) == 1


def test_openai_completion_resumes_live_paused_task_by_task_id():
    auth = FakeAuth()
    maf = FakeMAF()
    maf.seed_session(
        "owui-live-paused",
        subject_id="7",
        status="paused",
        active=True,
        pending_user_input="Approve the project.",
    )
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "core-services-agent",
                    "session_id": "owui-live-paused",
                    "messages": [{"role": "user", "content": "Approved"}],
                },
                headers=HEADERS,
            )
    assert res.status_code == 200
    assert res.json()["choices"][0]["message"]["content"].startswith(
        "Live paused task"
    )
    resumed = [
        request
        for request in maf.requests
        if request.method == "POST" and request.url.path.endswith("/resume")
    ]
    assert resumed[0].url.path == "/tasks/t1/resume"


def test_chatbot_id_can_read_legacy_email_owned_task():
    auth = FakeAuth()
    maf = FakeMAF()
    maf.seed_session("legacy-1", subject_id="user@example.com")
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.get("/tasks/session/legacy-1", headers=HEADERS)
    assert res.status_code == 200


def test_openai_errors_have_openai_shape():
    with _make_client() as client:
        res = client.post(
            "/v1/chat/completions",
            json={
                "model": "core-services-agent",
                "messages": [{"role": "user", "content": "hello"}],
            },
        )
    assert res.status_code == 401
    assert res.json()["error"]["type"] == "authentication_error"


def test_openai_streaming_returns_sse_and_terminal_result():
    auth = FakeAuth()
    maf = FakeMAF()
    with _patched(auth, maf):
        with _make_client() as client:
            with client.stream(
                "POST",
                "/v1/chat/completions",
                json={
                    "model": "core-services-agent",
                    "session_id": "stream-1",
                    "stream": True,
                    "messages": [{"role": "user", "content": "inspect the stack"}],
                },
                headers=HEADERS,
            ) as response:
                body = b"".join(response.iter_bytes()).decode()
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "Evidence-backed final report." in body
    assert body.endswith("data: [DONE]\n\n")