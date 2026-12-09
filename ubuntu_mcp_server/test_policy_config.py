import json
import tempfile
import unittest
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from server.main import add_policy_endpoint, create_secure_policy, load_policy_config


class PolicyConfigTests(unittest.TestCase):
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
