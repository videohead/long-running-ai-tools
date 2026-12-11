import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp.server.mcpserver import MCPServer
from server.main import (
    SecurityChecker,
    SecurityViolation,
    add_policy_endpoint,
    create_ubuntu_mcp_server,
    create_secure_policy,
    load_policy_config,
)


class PolicyConfigTests(unittest.TestCase):
    def test_display_path_hides_container_host_prefix(self):
        with patch.dict(os.environ, {"HOST_ROOT": "/host"}):
            checker = SecurityChecker(create_secure_policy())

        self.assertEqual(
            checker.display_path("/host/opt/dev-projects/audiobrain"),
            "/opt/dev-projects/audiobrain",
        )

    def test_execute_command_tool_returns_actionable_error_data(self):
        server = create_ubuntu_mcp_server(create_secure_policy())

        async def call_tool():
            return await server.call_tool(
                "execute_command",
                {"command": "ls /opt; echo done"},
            )

        import asyncio

        result = asyncio.run(call_tool())
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["error"])
        self.assertEqual(payload["tool"], "execute_command")
        self.assertEqual(payload["error_type"], "SecurityViolation")
        self.assertIn("Run one command per tool call", payload["message"])
        self.assertIn("working_dir", payload["suggestion"])

    def test_nonzero_command_exit_is_structured_error_data(self):
        server = create_ubuntu_mcp_server(create_secure_policy())

        async def call_tool():
            return await server.call_tool(
                "execute_command",
                {"command": "ls /definitely-not-present"},
            )

        import asyncio

        result = asyncio.run(call_tool())
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["error"])
        self.assertEqual(payload["error_type"], "CommandExitError")
        self.assertNotEqual(payload["return_code"], 0)
        self.assertTrue(payload["retryable"])

    def test_direct_execution_rejects_shell_syntax_with_actionable_error(self):
        checker = SecurityChecker(create_secure_policy())

        with self.assertRaisesRegex(
            SecurityViolation,
            "Run one command per tool call",
        ):
            checker.validate_command("ls /opt; echo done")

    def test_loads_valid_policy_values(self):
        with tempfile.TemporaryDirectory(dir="/host/tmp") as directory:
            path = Path(directory) / "policy.json"
            path.write_text(
                json.dumps(
                    {
                        "security": {
                            "max_command_timeout": 12,
                            "allow_sudo": False,
                            "allowed_commands": ["ls"],
                        }
                    }
                ),
                encoding="utf-8",
            )

            policy = load_policy_config(create_secure_policy(), str(path))

        self.assertEqual(policy.max_command_timeout, 12)
        self.assertFalse(policy.allow_sudo)
        self.assertEqual(policy.allowed_commands, ["ls"])

    def test_rejects_unknown_policy_fields(self):
        with tempfile.TemporaryDirectory(dir="/host/tmp") as directory:
            path = Path(directory) / "policy.json"
            path.write_text(json.dumps({"security": {"allow_everything": True}}), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "Unknown security policy fields"):
                load_policy_config(create_secure_policy(), str(path))

    def test_policy_endpoint_is_read_only(self):
        server = MCPServer("test")
        app = add_policy_endpoint(
            server.streamable_http_app(host="127.0.0.1"),
            create_secure_policy(),
            "secure",
            "/policy.json",
        )
        policy_routes = [route for route in app.routes if getattr(route, "path", None) == "/policy"]

        self.assertEqual(len(policy_routes), 1)
        self.assertEqual(policy_routes[0].methods, {"GET", "HEAD"})


if __name__ == "__main__":
    unittest.main()
