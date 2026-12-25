"""Tests for ssh_mcp.pool using fake paramiko clients and sockets."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from ssh_mcp.config import Config, Defaults, ServerConfig
from ssh_mcp.pool import SshPool


class FakeChannel:
    def __init__(
        self,
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        exit_code: int = 0,
        ready: bool = True,
        exec_error: BaseException | None = None,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.ready = ready
        self.exec_error = exec_error
        self.commands: list[str] = []
        self.closed = False
        self.eof_received = False
        self.close_calls = 0
        self.timeout: float | None = None

    def recv_ready(self) -> bool:
        return bool(self.stdout)

    def recv(self, size: int) -> bytes:
        chunk, self.stdout = self.stdout[:size], self.stdout[size:]
        return chunk

    def recv_stderr_ready(self) -> bool:
        return bool(self.stderr)

    def recv_stderr(self, size: int) -> bytes:
        chunk, self.stderr = self.stderr[:size], self.stderr[size:]
        return chunk

    def exit_status_ready(self) -> bool:
        return self.ready

    def recv_exit_status(self) -> int:
        return self.exit_code

    def exec_command(self, command: str) -> None:
        self.commands.append(command)
        if self.exec_error is not None:
            raise self.exec_error

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


class FakeTransport:
    def __init__(
        self,
        channels: list[object] | None = None,
        *,
        active: bool = True,
    ) -> None:
        self.active = active
        self.keepalive: int | None = None
        self._pending = list(channels or [])
        self.opened: list[FakeChannel] = []
        self.open_session_timeouts: list[float | None] = []

    def is_active(self) -> bool:
        return self.active

    def set_keepalive(self, seconds: int) -> None:
        self.keepalive = seconds

    def open_session(self, timeout: float | None = None) -> FakeChannel:
        self.open_session_timeouts.append(timeout)
        action = self._pending.pop(0) if self._pending else FakeChannel()
        if isinstance(action, BaseException):
            raise action
        assert isinstance(action, FakeChannel)
        self.opened.append(action)
        return action


class FakeSocket:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeSocksSocket:
    instances: list[FakeSocksSocket] = []

    def __init__(self) -> None:
        self.proxy = None
        self.timeout = None
        self.connect_calls: list[tuple[str, int]] = []
        self.closed = False
        FakeSocksSocket.instances.append(self)

    def set_proxy(self, proxy_type, host, port, rdns: bool = False) -> None:
        self.proxy = (proxy_type, host, port, rdns)

    def settimeout(self, timeout) -> None:
        self.timeout = timeout

    def connect(self, address) -> None:
        self.connect_calls.append(address)
        raise OSError("proxy refused connection")

    def close(self) -> None:
        self.closed = True


def make_client_factory(
    transports: list[FakeTransport] | None = None,
    connect_errors: list[BaseException] | None = None,
):
    pending_transports = list(transports or [])
    pending_errors = list(connect_errors or [])
    created: list = []

    class FakeClient:
        def __init__(self) -> None:
            self.transport = (
                pending_transports.pop(0) if pending_transports else FakeTransport()
            )
            self.connect_calls: list[dict] = []
            self.close_calls = 0
            self.policy = None
            created.append(self)

        def load_system_host_keys(self) -> None:
            pass

        def set_missing_host_key_policy(self, policy) -> None:
            self.policy = policy

        def connect(self, **kwargs) -> None:
            self.connect_calls.append(kwargs)
            if pending_errors:
                error = pending_errors.pop(0)
                if error is not None:
                    raise error

        def get_transport(self) -> FakeTransport:
            return self.transport

        def close(self) -> None:
            self.close_calls += 1
            self.transport.active = False

    return FakeClient, created


def make_server(name: str = "srv", **overrides) -> ServerConfig:
    values = {
        "name": name,
        "host": "10.0.0.9",
        "port": 22,
        "user": "deployuser",
        "auth": "password",
        "key": None,
        "key_pass": None,
        "password": "topsecret",
        "proxy": "direct",
        "description": "test server",
        "connect_timeout_s": 1.0,
        "command_timeout_s": 1.0,
        "max_output_chars": 1000,
        "default_proxy": None,
    }
    values.update(overrides)
    return ServerConfig(**values)


def make_pool(*servers: ServerConfig) -> SshPool:
    return SshPool(
        Config(defaults=Defaults(), servers={sc.name: sc for sc in servers})
    )


class PoolTestCase(unittest.TestCase):
    def install_fakes(
        self,
        *,
        transports: list[FakeTransport] | None = None,
        connect_errors: list[BaseException] | None = None,
    ):
        factory, created = make_client_factory(transports, connect_errors)
        self.enterContext(mock.patch("ssh_mcp.pool.paramiko.SSHClient", factory))
        create_connection = self.enterContext(
            mock.patch(
                "ssh_mcp.pool.socket.create_connection",
                side_effect=lambda *args, **kwargs: FakeSocket(),
            )
        )
        return created, create_connection

    def test_list_servers_hides_connection_details(self) -> None:
        self.install_fakes()
        pool = make_pool(
            make_server(
                "alpha",
                host="203.0.113.10",
                user="deployuser",
                password="supersecret",
                description="alpha desc",
            ),
            make_server(
                "beta",
                host="203.0.113.11",
                user="otheruser",
                password="othersecret",
                description="beta desc",
            ),
        )
        self.assertEqual(
            pool.list_servers(),
            [
                {"name": "alpha", "description": "alpha desc", "connected": False},
                {"name": "beta", "description": "beta desc", "connected": False},
            ],
        )

        self.assertTrue(pool.run_command("alpha", "echo hi")["ok"])
        servers = pool.list_servers()
        self.assertEqual(
            servers,
            [
                {"name": "alpha", "description": "alpha desc", "connected": True},
                {"name": "beta", "description": "beta desc", "connected": False},
            ],
        )
        for entry in servers:
            self.assertEqual(set(entry), {"name", "description", "connected"})
        serialized = json.dumps(servers)
        for secret in ("203.0.113.10", "deployuser", "supersecret"):
            self.assertNotIn(secret, serialized)

    def test_run_command_success(self) -> None:
        channel = FakeChannel(stdout=b"hello\n", stderr=b"warn\n", exit_code=0)
        transport = FakeTransport([channel])
        created, _ = self.install_fakes(transports=[transport])
        pool = make_pool(make_server())

        result = pool.run_command("srv", "uname -a", timeout_s=2.5)

        self.assertEqual(channel.commands, ["uname -a"])
        self.assertEqual(channel.timeout, 2.5)
        self.assertTrue(channel.closed)
        self.assertEqual(
            result,
            {
                "ok": True,
                "exit_code": 0,
                "stdout": "hello\n",
                "stderr": "warn\n",
                "truncated": False,
                "duration_ms": result["duration_ms"],
            },
        )
        self.assertIsInstance(result["duration_ms"], int)
        self.assertGreaterEqual(result["duration_ms"], 0)
        self.assertEqual(transport.keepalive, 30)
        self.assertEqual(len(created), 1)
        connect_kwargs = created[0].connect_calls[0]
        self.assertEqual(connect_kwargs["hostname"], "10.0.0.9")
        self.assertEqual(connect_kwargs["port"], 22)
        self.assertEqual(connect_kwargs["username"], "deployuser")
        self.assertEqual(connect_kwargs["password"], "topsecret")
        self.assertEqual(connect_kwargs["timeout"], 1.0)

    def test_run_command_non_zero_exit(self) -> None:
        channel = FakeChannel(exit_code=7, stderr=b"boom\n")
        self.install_fakes(transports=[FakeTransport([channel])])
        pool = make_pool(make_server())

        result = pool.run_command("srv", "false")

        self.assertFalse(result["ok"])
        self.assertEqual(result["exit_code"], 7)
        self.assertEqual(result["stdout"], "")
        self.assertEqual(result["stderr"], "boom\n")
        self.assertFalse(result["truncated"])

    def test_run_command_truncates_output(self) -> None:
        channel = FakeChannel(stdout=b"0123456789", stderr=b"abcdef")
        self.install_fakes(transports=[FakeTransport([channel])])
        pool = make_pool(make_server(max_output_chars=5))

        result = pool.run_command("srv", "cmd")

        self.assertTrue(result["ok"])
        self.assertEqual(result["stdout"], "01234")
        self.assertEqual(result["stderr"], "abcde")
        self.assertTrue(result["truncated"])

    def test_run_command_timeout(self) -> None:
        channel = FakeChannel(ready=False)
        self.install_fakes(transports=[FakeTransport([channel])])
        pool = make_pool(make_server(command_timeout_s=5.0))

        result = pool.run_command("srv", "sleep 10", timeout_s=0.05)

        self.assertFalse(result["ok"])
        self.assertIsNone(result["exit_code"])
        self.assertIn("timed out", result["error"])
        self.assertEqual(result["stdout"], "")
        self.assertTrue(channel.closed)
        self.assertEqual(channel.close_calls, 1)

    def test_run_command_reuses_pooled_client(self) -> None:
        transport = FakeTransport()
        created, _ = self.install_fakes(transports=[transport])
        pool = make_pool(make_server())

        first = pool.run_command("srv", "first")
        second = pool.run_command("srv", "second")

        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertEqual(len(created), 1)
        self.assertEqual(len(created[0].connect_calls), 1)
        self.assertEqual(len(transport.opened), 2)
        self.assertEqual(transport.opened[0].commands, ["first"])
        self.assertEqual(transport.opened[1].commands, ["second"])

    def test_proxy_route_falls_back_to_direct_and_caches_route(self) -> None:
        FakeSocksSocket.instances = []
        created, create_connection = self.install_fakes()
        self.enterContext(
            mock.patch("ssh_mcp.pool.socks.socksocket", FakeSocksSocket)
        )
        pool = make_pool(make_server(proxy="socks5://127.0.0.1:1080"))

        first = pool.run_command("srv", "echo one")
        self.assertTrue(first["ok"])
        self.assertEqual(len(FakeSocksSocket.instances), 1)
        self.assertTrue(FakeSocksSocket.instances[0].closed)
        self.assertEqual(
            FakeSocksSocket.instances[0].connect_calls, [("10.0.0.9", 22)]
        )
        self.assertEqual(create_connection.call_count, 1)
        self.assertEqual(len(created), 1)
        self.assertEqual(
            pool.close_connection("srv"), {"ok": True, "closed": ["srv"]}
        )

        second = pool.run_command("srv", "echo two")
        self.assertTrue(second["ok"])
        self.assertEqual(len(FakeSocksSocket.instances), 1)
        self.assertEqual(create_connection.call_count, 2)
        self.assertEqual(len(created), 2)

    def test_channel_open_failure_retries_once(self) -> None:
        first_transport = FakeTransport([OSError("channel open failed")])
        second_transport = FakeTransport()
        created, _ = self.install_fakes(
            transports=[first_transport, second_transport]
        )
        pool = make_pool(make_server())

        result = pool.run_command("srv", "echo ok")

        self.assertTrue(result["ok"])
        self.assertEqual(len(created), 2)
        self.assertEqual(len(created[0].connect_calls), 1)
        self.assertEqual(created[0].close_calls, 1)
        self.assertEqual(created[1].close_calls, 0)
        self.assertEqual(first_transport.opened, [])
        self.assertEqual(len(second_transport.opened), 1)
        self.assertEqual(second_transport.opened[0].commands, ["echo ok"])

    def test_exec_failure_is_not_retried(self) -> None:
        channel = FakeChannel(exec_error=RuntimeError("exec refused"))
        created, _ = self.install_fakes(transports=[FakeTransport([channel])])
        pool = make_pool(make_server())

        result = pool.run_command("srv", "echo hi")

        self.assertFalse(result["ok"])
        self.assertIn("failed to start command", result["error"])
        self.assertEqual(channel.commands, ["echo hi"])
        self.assertTrue(channel.closed)
        self.assertEqual(len(created), 1)
        self.assertEqual(len(created[0].connect_calls), 1)
        self.assertEqual(created[0].close_calls, 1)
        self.assertIsNone(result.get("exit_code"))

    def test_unknown_server_error(self) -> None:
        created, _ = self.install_fakes()
        pool = make_pool(make_server("known"))

        result = pool.run_command("missing", "ls")

        self.assertFalse(result["ok"])
        self.assertIn("unknown server 'missing'", result["error"])
        self.assertIn("known", result["error"])
        self.assertEqual(created, [])

    def test_secret_is_scrubbed_from_connection_errors(self) -> None:
        secret = "hunter2-secret"
        self.install_fakes(
            connect_errors=[RuntimeError(f"authentication failed for {secret}")]
        )
        pool = make_pool(make_server(password=secret))

        result = pool.run_command("srv", "echo hi")

        self.assertFalse(result["ok"])
        self.assertNotIn(secret, result["error"])
        self.assertIn("***", result["error"])
        self.assertIn("failed to connect to server 'srv'", result["error"])

    def test_close_connection_closes_client(self) -> None:
        created, _ = self.install_fakes()
        pool = make_pool(make_server())

        self.assertTrue(pool.run_command("srv", "echo hi")["ok"])
        self.assertEqual(
            pool.list_servers(),
            [{"name": "srv", "description": "test server", "connected": True}],
        )

        result = pool.close_connection("srv")
        self.assertEqual(result, {"ok": True, "closed": ["srv"]})
        self.assertEqual(created[0].close_calls, 1)
        self.assertFalse(created[0].transport.active)
        self.assertFalse(pool.list_servers()[0]["connected"])
        self.assertEqual(pool.close_connection("srv"), {"ok": True, "closed": []})
        self.assertEqual(created[0].close_calls, 1)


if __name__ == "__main__":
    unittest.main()
