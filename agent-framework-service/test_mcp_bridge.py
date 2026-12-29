import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from starlette.testclient import TestClient

import mcp_bridge
import mcp_http_bridge

INIT_ENV_SCRIPT = Path(__file__).resolve().parent / "scripts" / "init-env.sh"

KEY = "a" * 64
HEADERS = {
    "Authorization": f"Bearer {KEY}",
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-03-26",
}


def rpc_result(response):
    if response.headers["content-type"].startswith("application/json"):
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data: "):
            return json.loads(line.removeprefix("data: "))
    raise AssertionError(f"Missing MCP response in {response.text!r}")


def rpc_request(method, request_id, params=None):
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}


def async_client(response=None, error=None):
    client = AsyncMock()
    if error is not None:
        client.get.side_effect = error
    else:
        client.get.return_value = response
        client.post.return_value = response
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=client)
    context.__aexit__ = AsyncMock(return_value=None)
    return context, client


class HttpBridgeTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(
            mcp_http_bridge.create_app(KEY), base_url="http://localhost:8642"
        )
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_auth_required_for_mcp_and_forward_auth(self):
        for path in ("/mcp", "/mcp/", "/_authorize"):
            for headers in ({}, {"Authorization": f"Bearer {'b' * 64}"}):
                with self.subTest(path=path, headers=headers):
                    response = self.client.get(path, headers=headers)
                    self.assertEqual(response.status_code, 401)
                    self.assertTrue(response.headers["www-authenticate"].startswith("Bearer"))
        self.assertEqual(self.client.get("/_authorize", headers=HEADERS).status_code, 204)

    def test_all_mcp_methods_and_malformed_credentials_are_rejected(self):
        for method in ("GET", "POST", "DELETE"):
            response = self.client.request(method, "/mcp")
            self.assertEqual(response.status_code, 401)
        response = self.client.get(
            "/mcp", headers=[(b"authorization", b"Bearer \xff")]
        )
        self.assertEqual(response.status_code, 401)
        response = self.client.get(
            "/mcp",
            headers=[
                (b"authorization", f"Bearer {KEY}".encode()),
                (b"authorization", b"Bearer other"),
            ],
        )
        self.assertEqual(response.status_code, 401)

    def test_liveness_and_dependency_readiness(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        response = httpx.Response(200, request=httpx.Request("GET", "http://upstream/ready"))
        context, _ = async_client(response)
        with patch.object(mcp_http_bridge.httpx, "AsyncClient", return_value=context):
            self.assertEqual(self.client.get("/ready").json(), {"status": "ready"})

        context, _ = async_client(error=httpx.ConnectError("upstream unavailable"))
        with patch.object(mcp_http_bridge.httpx, "AsyncClient", return_value=context):
            response = self.client.get("/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})

    def test_initialize_list_and_call_shared_tool(self):
        init = rpc_request(
            "initialize",
            1,
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "bridge-test", "version": "1"},
            },
        )
        response = self.client.post("/mcp", headers=HEADERS, json=init)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(rpc_result(response)["result"]["serverInfo"]["name"], "agent-framework")

        response = self.client.post(
            "/mcp", headers=HEADERS, json=rpc_request("tools/list", 2)
        )
        self.assertEqual(response.status_code, 200)
        tools = rpc_result(response)["result"]["tools"]
        self.assertEqual(
            {tool["name"] for tool in tools},
            {
                "agent_chat",
                "agent_diagnostics",
                "agent_new_session",
                "agent_task_submit",
                "agent_task_status",
                "agent_task_resume",
                "agent_task_cancel",
            },
        )
        chat = next(tool for tool in tools if tool["name"] == "agent_chat")
        self.assertIn("model", chat["inputSchema"]["properties"])

        upstream = httpx.Response(
            200,
            json={
                "session_id": "session-1",
                "model": "chosen-model",
                "status": "incomplete",
                "response": "Work remains.",
            },
            request=httpx.Request("POST", "http://upstream/chat"),
        )
        context, client = async_client(upstream)
        with patch.object(mcp_bridge.httpx, "AsyncClient", return_value=context):
            response = self.client.post(
                "/mcp",
                headers=HEADERS,
                json=rpc_request(
                    "tools/call",
                    3,
                    {
                        "name": "agent_chat",
                        "arguments": {
                            "message": "Continue",
                            "session_id": "session-1",
                            "model": "chosen-model",
                        },
                    },
                ),
            )
        self.assertEqual(response.status_code, 200)
        result = rpc_result(response)["result"]
        self.assertIn("status: incomplete", result["content"][0]["text"])
        self.assertIn("Work remains.", result["content"][0]["text"])
        client.post.assert_awaited_once_with(
            f"{mcp_bridge.AF_BASE.rstrip('/')}/chat",
            json={"message": "Continue", "session_id": "session-1", "model": "chosen-model"},
        )

    def test_harness_status_contract_matches_chat_response(self):
        for status in ("completed", "incomplete", "failed"):
            with self.subTest(status=status):
                self.assertEqual(
                    mcp_bridge._validated_harness_status(f"  {status.upper()}  "),
                    status,
                )

        for status in (None, "", "success", "error", "unknown"):
            with self.subTest(status=status), self.assertRaisesRegex(
                ValueError, "Invalid harness response.status"
            ):
                mcp_bridge._validated_harness_status(status)

    def test_unknown_harness_status_is_visible_in_mcp_content(self):
        upstream = httpx.Response(
            200,
            json={
                "session_id": "session-1",
                "model": "chosen-model",
                "status": "routing",
                "response": "Intake is still running.",
            },
            request=httpx.Request("POST", "http://upstream/chat"),
        )
        context, _ = async_client(upstream)
        with patch.object(mcp_bridge.httpx, "AsyncClient", return_value=context):
            response = self.client.post(
                "/mcp",
                headers=HEADERS,
                json=rpc_request(
                    "tools/call",
                    3,
                    {
                        "name": "agent_chat",
                        "arguments": {"message": "Continue"},
                    },
                ),
            )

        self.assertEqual(response.status_code, 200)
        result = rpc_result(response)["result"]
        payload = json.loads(result["content"][0]["text"])
        self.assertTrue(payload["error"])
        self.assertEqual(payload["error_type"], "InvalidHarnessStatus")
        self.assertEqual(payload["received_status"], "routing")
        self.assertIn("Intake is still running.", payload["response"])
        self.assertFalse(result["isError"])

    def test_untrusted_origin_and_host_are_rejected(self):
        request = rpc_request("tools/list", 1)
        response = self.client.post(
            "/mcp", headers={**HEADERS, "Origin": "https://attacker.example"}, json=request
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            "/mcp", headers={**HEADERS, "Host": "attacker.example"}, json=request
        )
        self.assertEqual(response.status_code, 421)


class SecretTests(unittest.TestCase):
    """Cover scripts/init-env.sh, the host-side provisioning path.

    The key is created on the host and bind-mounted read-only into the
    agent-framework, agent-framework-mcp, and browser-mcp containers.
    """

    def run_init_env(self, project_dir):
        script_dir = Path(project_dir) / "scripts"
        script_dir.mkdir(parents=True, exist_ok=True)
        copied = script_dir / "init-env.sh"
        shutil.copy2(INIT_ENV_SCRIPT, copied)
        return subprocess.run(
            ["sh", str(copied)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_secret_is_created_once_with_private_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_init_env(directory)
            self.assertEqual(result.returncode, 0, result.stderr)

            path = Path(directory) / ".env.mcp-bridge"
            original = path.read_text()
            self.assertEqual(len(mcp_http_bridge.load_api_key_file(path)), 64)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            # Re-running must preserve the existing key so restarts do not
            # invalidate configured MCP clients.
            self.assertEqual(self.run_init_env(directory).returncode, 0)
            self.assertEqual(path.read_text(), original)

    def test_existing_env_key_is_preserved_and_loaded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env.mcp-bridge"
            path.write_text(f"MCP_BRIDGE_API_KEY={KEY}\n")

            self.assertEqual(self.run_init_env(directory).returncode, 0)

            self.assertEqual(mcp_http_bridge.load_api_key_file(path), KEY)
            with patch.dict(os.environ, {"MCP_BRIDGE_ENV_FILE": str(path)}, clear=True):
                self.assertEqual(mcp_http_bridge.load_api_key(), KEY)

    def test_unusable_existing_key_file_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env.mcp-bridge"
            path.write_text("MCP_BRIDGE_API_KEY=short\n")

            result = self.run_init_env(directory)

            # Never silently replace an operator-managed file.
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_text(), "MCP_BRIDGE_API_KEY=short\n")

    def test_missing_weak_and_conflicting_keys_fail_closed(self):
        for environment in (
            {},
            {"MCP_BRIDGE_API_KEY": "short"},
            {"MCP_BRIDGE_API_KEY": "x" * 32 + " "},
            {"MCP_BRIDGE_API_KEY": "x" * 32 + "\N{SNOWMAN}"},
            {"MCP_BRIDGE_ENV_FILE": "/missing/.env"},
            {"MCP_BRIDGE_ENV_FILE": "/missing/.env", "MCP_BRIDGE_API_KEY": KEY},
        ):
            with self.subTest(environment=environment):
                with patch.dict(os.environ, environment, clear=True):
                    with self.assertRaises(RuntimeError):
                        mcp_http_bridge.load_api_key()
        with self.assertRaises(RuntimeError):
            mcp_http_bridge.create_app("")

    def test_symlink_secret_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env.mcp-bridge"
            path.symlink_to(Path(directory) / "missing")

            result = self.run_init_env(directory)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not a regular file", result.stderr)


class StdioBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_still_initializes_and_lists_the_same_tools(self):
        server = StdioServerParameters(
            command=sys.executable,
            args=[str(Path(mcp_bridge.__file__).resolve())],
        )
        async with stdio_client(server) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.list_tools()
        self.assertEqual(
            {tool.name for tool in result.tools},
            {
                "agent_chat",
                "agent_diagnostics",
                "agent_new_session",
                "agent_task_submit",
                "agent_task_status",
                "agent_task_resume",
                "agent_task_cancel",
            },
        )


if __name__ == "__main__":
    unittest.main()
