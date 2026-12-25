"""Tests for ssh_mcp.server tool registration and tool calls."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

from ssh_mcp.server import build_server, reset_pool


def call_tool(server, name: str, arguments: dict) -> dict:
    result = asyncio.run(server.call_tool(name, arguments))
    for item in result.content:
        text = getattr(item, "text", None)
        if text is not None:
            return json.loads(text)
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return structured
    raise AssertionError(f"tool {name} returned no text content")


class ServerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._env_backup = dict(os.environ)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        reset_pool()

    def tearDown(self) -> None:
        reset_pool()
        os.environ.clear()
        os.environ.update(self._env_backup)

    def test_build_server_lists_expected_tools(self) -> None:
        server = build_server()
        tools = asyncio.run(server.list_tools())
        names = {tool.name for tool in tools}
        self.assertEqual(
            names,
            {
                "list_servers",
                "run_command",
                "upload_file",
                "download_file",
                "close_connection",
            },
        )
        self.assertEqual(len(tools), 5)

    def test_list_servers_with_missing_config_returns_error(self) -> None:
        missing = self.tmp / "missing.toml"
        os.environ["SSH_MCP_CONFIG"] = str(missing)
        server = build_server()

        payload = call_tool(server, "list_servers", {})

        self.assertIs(payload["ok"], False)
        self.assertIn("ConfigError", payload["error"])
        self.assertIn("config file not found", payload["error"])
        self.assertNotIn("servers", payload)

    def test_list_servers_with_temp_config_hides_connection_details(self) -> None:
        config_path = self.tmp / "config.toml"
        config_path.write_text(
            '[[servers]]\n'
            'name = "demo"\n'
            'host = "203.0.113.20"\n'
            'user = "deploy"\n'
            'auth = "agent"\n'
            'description = "demo server"\n',
            encoding="utf-8",
        )
        os.environ["SSH_MCP_CONFIG"] = str(config_path)
        server = build_server()

        payload = call_tool(server, "list_servers", {})

        self.assertEqual(
            payload,
            {
                "ok": True,
                "servers": [
                    {"name": "demo", "description": "demo server", "connected": False}
                ],
            },
        )
        serialized = json.dumps(payload)
        self.assertNotIn("203.0.113.20", serialized)
        self.assertNotIn("deploy", serialized)

    def test_run_command_validates_arguments(self) -> None:
        server = build_server()

        payload = call_tool(server, "run_command", {"server": "", "command": "ls"})
        self.assertEqual(
            payload,
            {"ok": False, "error": "'server' must be a non-empty string"},
        )

        payload = call_tool(server, "run_command", {"server": "srv", "command": "  "})
        self.assertEqual(
            payload,
            {"ok": False, "error": "'command' must be a non-empty string"},
        )


if __name__ == "__main__":
    unittest.main()
