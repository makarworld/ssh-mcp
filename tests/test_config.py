"""Tests for ssh_mcp.config."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from ssh_mcp.config import (
    DEFAULT_COMMAND_TIMEOUT_S,
    DEFAULT_CONNECT_TIMEOUT_S,
    DEFAULT_MAX_OUTPUT_CHARS,
    ConfigError,
    Defaults,
    ServerConfig,
    load_config,
    proxy_candidates,
)


class ConfigTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._env_backup = dict(os.environ)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._env_backup)

    def write_config(self, content: str) -> Path:
        path = self.tmp / "config.toml"
        path.write_text(content, encoding="utf-8")
        return path

    def load_text(self, content: str):
        return load_config(self.write_config(content))

    def test_loads_key_password_and_agent_profiles(self) -> None:
        (self.tmp / "id_dummy").write_text("dummy key material\n", encoding="utf-8")
        os.environ["SSH_MCP_TEST_PASSWORD"] = "env-secret"
        os.environ["SSH_MCP_TEST_KEY_PASS"] = "env-key-secret"
        cfg = self.load_text(
            """
[[servers]]
name = "keybox"
host = "key.example.test"
port = 2222
user = "deploy"
auth = "key"
key = "id_dummy"
key_pass = "key-secret"
description = "key auth"

[[servers]]
name = "keybox-env"
host = "key2.example.test"
user = "deploy"
auth = "key"
key = "id_dummy"
key_pass_env = "SSH_MCP_TEST_KEY_PASS"

[[servers]]
name = "pass-direct"
host = "pass.example.test"
user = "root"
auth = "password"
password = "direct-secret"

[[servers]]
name = "pass-env"
host = "env.example.test"
user = "root"
auth = "password"
password_env = "SSH_MCP_TEST_PASSWORD"

[[servers]]
name = "agentbox"
host = "agent.example.test"
user = "ubuntu"
auth = "agent"
"""
        )

        self.assertEqual(
            set(cfg.servers),
            {"keybox", "keybox-env", "pass-direct", "pass-env", "agentbox"},
        )

        keybox = cfg.servers["keybox"]
        self.assertEqual(keybox.host, "key.example.test")
        self.assertEqual(keybox.port, 2222)
        self.assertEqual(keybox.user, "deploy")
        self.assertEqual(keybox.auth, "key")
        self.assertEqual(Path(keybox.key or ""), self.tmp / "id_dummy")
        self.assertEqual(keybox.key_pass, "key-secret")
        self.assertIsNone(keybox.password)
        self.assertEqual(keybox.description, "key auth")
        self.assertEqual(keybox.proxy, "auto")

        keybox_env = cfg.servers["keybox-env"]
        self.assertEqual(Path(keybox_env.key or ""), self.tmp / "id_dummy")
        self.assertEqual(keybox_env.key_pass, "env-key-secret")
        self.assertEqual(keybox_env.port, 22)
        self.assertEqual(keybox_env.description, "")

        pass_direct = cfg.servers["pass-direct"]
        self.assertEqual(pass_direct.auth, "password")
        self.assertEqual(pass_direct.password, "direct-secret")
        self.assertIsNone(pass_direct.key)
        self.assertIsNone(pass_direct.key_pass)
        self.assertEqual(pass_direct.port, 22)

        pass_env = cfg.servers["pass-env"]
        self.assertEqual(pass_env.auth, "password")
        self.assertEqual(pass_env.password, "env-secret")

        agentbox = cfg.servers["agentbox"]
        self.assertEqual(agentbox.auth, "agent")
        self.assertIsNone(agentbox.key)
        self.assertIsNone(agentbox.key_pass)
        self.assertIsNone(agentbox.password)

    def test_default_values_without_defaults_table(self) -> None:
        cfg = self.load_text(
            """
[[servers]]
name = "srv"
host = "h.example.test"
user = "u"
auth = "agent"
"""
        )
        self.assertEqual(
            cfg.defaults,
            Defaults(
                connect_timeout_s=DEFAULT_CONNECT_TIMEOUT_S,
                command_timeout_s=DEFAULT_COMMAND_TIMEOUT_S,
                max_output_chars=DEFAULT_MAX_OUTPUT_CHARS,
                proxy=None,
            ),
        )
        srv = cfg.servers["srv"]
        self.assertEqual(srv.connect_timeout_s, DEFAULT_CONNECT_TIMEOUT_S)
        self.assertEqual(srv.command_timeout_s, DEFAULT_COMMAND_TIMEOUT_S)
        self.assertEqual(srv.max_output_chars, DEFAULT_MAX_OUTPUT_CHARS)
        self.assertEqual(srv.port, 22)
        self.assertIsNone(srv.default_proxy)

    def test_defaults_and_per_server_overrides(self) -> None:
        cfg = self.load_text(
            """
[defaults]
connect_timeout_s = 5
command_timeout_s = 12.5
max_output_chars = 4096
proxy = "socks5://127.0.0.1:1080"

[[servers]]
name = "inherits"
host = "a.example.test"
user = "u"
auth = "agent"

[[servers]]
name = "overrides"
host = "b.example.test"
user = "u"
auth = "agent"
proxy = "direct"
connect_timeout_s = 1.5
command_timeout_s = 2
max_output_chars = 64
"""
        )
        self.assertEqual(cfg.defaults.connect_timeout_s, 5.0)
        self.assertEqual(cfg.defaults.command_timeout_s, 12.5)
        self.assertEqual(cfg.defaults.max_output_chars, 4096)
        self.assertEqual(cfg.defaults.proxy, "socks5://127.0.0.1:1080")

        inherits = cfg.servers["inherits"]
        self.assertEqual(inherits.connect_timeout_s, 5.0)
        self.assertEqual(inherits.command_timeout_s, 12.5)
        self.assertEqual(inherits.max_output_chars, 4096)
        self.assertEqual(inherits.proxy, "auto")
        self.assertEqual(inherits.default_proxy, "socks5://127.0.0.1:1080")

        overrides = cfg.servers["overrides"]
        self.assertEqual(overrides.connect_timeout_s, 1.5)
        self.assertEqual(overrides.command_timeout_s, 2.0)
        self.assertEqual(overrides.max_output_chars, 64)
        self.assertEqual(overrides.proxy, "direct")
        self.assertEqual(overrides.default_proxy, "socks5://127.0.0.1:1080")

    def test_proxy_candidates(self) -> None:
        def server(proxy: str, default_proxy: str | None) -> ServerConfig:
            return ServerConfig(
                name="srv",
                host="h.example.test",
                port=22,
                user="u",
                auth="agent",
                key=None,
                key_pass=None,
                password=None,
                proxy=proxy,
                description="",
                connect_timeout_s=15.0,
                command_timeout_s=60.0,
                max_output_chars=100000,
                default_proxy=default_proxy,
            )

        proxy_url = "socks5://127.0.0.1:1080"
        default_url = "http://127.0.0.1:8080"
        cases = [
            ("direct", None, ["direct"]),
            ("direct", proxy_url, ["direct"]),
            ("auto", None, ["direct"]),
            ("auto", "direct", ["direct"]),
            ("auto", proxy_url, [proxy_url, "direct"]),
            (proxy_url, None, [proxy_url, "direct"]),
            (proxy_url, default_url, [proxy_url, "direct"]),
        ]
        for proxy, default_proxy, expected in cases:
            with self.subTest(proxy=proxy, default_proxy=default_proxy):
                self.assertEqual(
                    proxy_candidates(server(proxy, default_proxy)), expected
                )

    def assert_config_error(self, content: str, fragment: str) -> None:
        path = self.write_config(content)
        with self.assertRaises(ConfigError) as ctx:
            load_config(path)
        self.assertIn(fragment, str(ctx.exception))

    def test_missing_file(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            load_config(self.tmp / "does-not-exist.toml")
        self.assertIn("config file not found", str(ctx.exception))

    def test_invalid_toml(self) -> None:
        self.assert_config_error("[defaults\n", "invalid TOML")

    def test_unknown_top_level_key(self) -> None:
        self.assert_config_error(
            'bogus = true\n[[servers]]\nname = "srv"\nhost = "h"\nuser = "u"\n',
            "unknown top-level key(s): bogus",
        )

    def test_unknown_server_key(self) -> None:
        self.assert_config_error(
            '[[servers]]\nname = "srv"\nhost = "h"\nuser = "u"\nbogus = "x"\n',
            "unknown key(s): bogus",
        )

    def test_duplicate_server_name(self) -> None:
        self.assert_config_error(
            """
[[servers]]
name = "dup"
host = "a.example.test"
user = "u"

[[servers]]
name = "dup"
host = "b.example.test"
user = "u"
""",
            "duplicate server name: 'dup'",
        )

    def test_missing_key_file(self) -> None:
        self.assert_config_error(
            """
[[servers]]
name = "srv"
host = "h.example.test"
user = "u"
auth = "key"
key = "no_such_key"
""",
            "key file not found",
        )

    def test_missing_env_secret(self) -> None:
        env_name = "SSH_MCP_TEST_MISSING_PASSWORD"
        os.environ.pop(env_name, None)
        self.assert_config_error(
            f"""
[[servers]]
name = "srv"
host = "h.example.test"
user = "u"
auth = "password"
password_env = "{env_name}"
""",
            "is not set",
        )

        key_env = "SSH_MCP_TEST_MISSING_KEY_PASS"
        os.environ.pop(key_env, None)
        (self.tmp / "id_dummy").write_text("dummy\n", encoding="utf-8")
        self.assert_config_error(
            f"""
[[servers]]
name = "srv"
host = "h.example.test"
user = "u"
auth = "key"
key = "id_dummy"
key_pass_env = "{key_env}"
""",
            "is not set",
        )

    def test_invalid_proxy_scheme(self) -> None:
        self.assert_config_error(
            """
[[servers]]
name = "srv"
host = "h.example.test"
user = "u"
proxy = "ftp://127.0.0.1:21"
""",
            "scheme must be one of socks5, socks5h, http",
        )

    def test_proxy_auto_not_allowed_in_defaults(self) -> None:
        self.assert_config_error(
            '[defaults]\nproxy = "auto"\n',
            "proxy 'auto' is not allowed here",
        )

    def test_password_auth_without_password(self) -> None:
        self.assert_config_error(
            """
[[servers]]
name = "srv"
host = "h.example.test"
user = "u"
auth = "password"
""",
            "requires 'password' or 'password_env'",
        )


if __name__ == "__main__":
    unittest.main()
