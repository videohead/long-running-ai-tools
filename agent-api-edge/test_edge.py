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

    def __init__(self):
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/tasks" and request.method == "POST":
            return httpx.Response(
                202,
                json={
                    "task_id": "t1",
                    "session_id": json.loads(request.content)["session_id"],
                    "status": "pending",
                },
            )
        if path.startswith("/tasks/session/"):
            return httpx.Response(200, json={"status": "running", "session_id": path.rsplit("/", 1)[-1]})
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
    sent = json.loads(maf.requests[0].content)
    # Identity comes from the token, never from the request body.
    assert sent["subject_id"] == "user@example.com"
    assert sent["chat_id"] == "sb-1"
    assert maf.requests[0].headers.get("x-agent-api-caller") == "songbrain"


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
    sent = json.loads(maf.requests[0].content)
    assert "fix the graph" in sent["message"]
    assert "<client_context>" in sent["message"]
    assert "selected node: Oscillator1" in sent["message"]


def test_status_passthrough():
    auth = FakeAuth()
    maf = FakeMAF()
    with _patched(auth, maf):
        with _make_client() as client:
            res = client.get("/tasks/session/sb-1", headers=HEADERS)
    assert res.status_code == 200
    assert res.json()["status"] == "running"


def test_progress_passthrough():
    auth = FakeAuth()
    maf = FakeMAF()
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