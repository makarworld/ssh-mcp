"""Pooled SSH connections and remote operations for ssh-mcp."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import paramiko
import socks

from .config import Config, ServerConfig, proxy_candidates

_KEEPALIVE_S = 30
_READ_CHUNK_BYTES = 65536
_POLL_INTERVAL_S = 0.01


class _PoolError(Exception):
    """Internal error while dialing/using a connection."""


class _BeforeSendError(Exception):
    """Failure while opening a channel, before any command was sent."""


def _format_exc(exc: BaseException) -> str:
    text = str(exc).strip()
    name = type(exc).__name__
    return f"{name}: {text}" if text else name


class SshPool:
    def __init__(self, config: Config):
        self._config = config
        self._clients: dict[str, paramiko.SSHClient] = {}
        self._locks: dict[str, threading.Lock] = {
            name: threading.Lock() for name in config.servers
        }
        self._last_route: dict[str, str] = {}
        self._secrets: list[str] = sorted(
            {
                secret
                for sc in config.servers.values()
                for secret in (sc.password, sc.key_pass)
                if secret
            },
            key=len,
            reverse=True,
        )

    # ------------------------------------------------------------------ public

    def list_servers(self) -> list[dict]:
        result = []
        for name, sc in self._config.servers.items():
            client = self._clients.get(name)
            result.append(
                {
                    "name": name,
                    "description": sc.description,
                    "connected": self._is_active(client),
                }
            )
        return result

    def run_command(
        self, server: str, command: str, timeout_s: float | None = None
    ) -> dict:
        sc = self._config.servers.get(server)
        if sc is None:
            return self._unknown_server(server)
        timeout = sc.command_timeout_s if timeout_s is None else float(timeout_s)
        if timeout <= 0:
            return {"ok": False, "error": "timeout_s must be positive"}

        with self._locks[server]:
            start = time.monotonic()
            for attempt in range(2):
                try:
                    client = self._ensure_connected(sc)
                except _PoolError as exc:
                    return {"ok": False, "error": self._scrub(str(exc))}

                try:
                    chan = self._open_channel(client, timeout)
                except _BeforeSendError as exc:
                    self._drop_client(server)
                    if attempt == 0:
                        continue
                    msg = self._scrub(f"failed to open channel on '{server}': {exc}")
                    return {"ok": False, "error": msg}

                # Channel is open. From here on the command may have been sent:
                # never retry on failure, to avoid double execution.
                try:
                    chan.exec_command(command)
                except Exception as exc:
                    self._safe_close_channel(chan)
                    self._drop_client(server)
                    msg = self._scrub(
                        f"failed to start command on '{server}': {_format_exc(exc)}"
                    )
                    return {"ok": False, "error": msg}

                return self._read_command_result(sc, chan, timeout, start)

            return {"ok": False, "error": f"failed to open channel on '{server}'"}

    def upload_file(self, server: str, local_path: str, remote_path: str) -> dict:
        sc = self._config.servers.get(server)
        if sc is None:
            return self._unknown_server(server)
        local = Path(local_path)
        if not local.is_file():
            return {"ok": False, "error": f"local file not found: {local_path}"}

        with self._locks[server]:
            try:
                client = self._ensure_connected(sc)
            except _PoolError as exc:
                return {"ok": False, "error": self._scrub(str(exc))}

            try:
                sftp = client.open_sftp()
            except Exception as exc:
                self._drop_client(server)
                msg = self._scrub(
                    f"failed to open SFTP on '{server}': {_format_exc(exc)}"
                )
                return {"ok": False, "error": msg}

            try:
                sftp.put(str(local), remote_path)
                size = local.stat().st_size
            except Exception as exc:
                self._maybe_drop_dead(server, client)
                msg = self._scrub(
                    f"upload to '{server}' failed: {_format_exc(exc)}"
                )
                return {"ok": False, "error": msg}
            finally:
                try:
                    sftp.close()
                except Exception:
                    pass

            return {
                "ok": True,
                "bytes": size,
                "local_path": str(local_path),
                "remote_path": remote_path,
            }

    def download_file(self, server: str, remote_path: str, local_path: str) -> dict:
        sc = self._config.servers.get(server)
        if sc is None:
            return self._unknown_server(server)

        with self._locks[server]:
            try:
                client = self._ensure_connected(sc)
            except _PoolError as exc:
                return {"ok": False, "error": self._scrub(str(exc))}

            try:
                sftp = client.open_sftp()
            except Exception as exc:
                self._drop_client(server)
                msg = self._scrub(
                    f"failed to open SFTP on '{server}': {_format_exc(exc)}"
                )
                return {"ok": False, "error": msg}

            try:
                sftp.get(remote_path, local_path)
                size = Path(local_path).stat().st_size
            except Exception as exc:
                self._maybe_drop_dead(server, client)
                msg = self._scrub(
                    f"download from '{server}' failed: {_format_exc(exc)}"
                )
                return {"ok": False, "error": msg}
            finally:
                try:
                    sftp.close()
                except Exception:
                    pass

            return {
                "ok": True,
                "bytes": size,
                "local_path": local_path,
                "remote_path": remote_path,
            }

    def close_connection(self, server: str | None = None) -> dict:
        if server is None:
            closed: list[str] = []
            for name in list(self._config.servers):
                with self._locks[name]:
                    if self._clients.get(name) is not None:
                        self._drop_client(name)
                        closed.append(name)
            return {"ok": True, "closed": closed}

        if server not in self._config.servers:
            return self._unknown_server(server)
        with self._locks[server]:
            had_client = self._clients.get(server) is not None
            if had_client:
                self._drop_client(server)
        return {"ok": True, "closed": [server] if had_client else []}

    def close_all(self) -> None:
        self.close_connection(None)

    # ---------------------------------------------------------------- internal

    def _scrub(self, text: str) -> str:
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, "***")
        return text

    def _unknown_server(self, server: str) -> dict:
        names = ", ".join(self._config.servers) or "(none)"
        return {
            "ok": False,
            "error": f"unknown server '{server}'. Available: {names}",
        }

    @staticmethod
    def _is_active(client: paramiko.SSHClient | None) -> bool:
        if client is None:
            return False
        transport = client.get_transport()
        return transport is not None and transport.is_active()

    def _drop_client(self, name: str) -> None:
        client = self._clients.pop(name, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _maybe_drop_dead(self, name: str, client: paramiko.SSHClient) -> None:
        if not self._is_active(client):
            self._drop_client(name)

    def _ensure_connected(self, sc: ServerConfig) -> paramiko.SSHClient:
        client = self._clients.get(sc.name)
        if self._is_active(client):
            assert client is not None
            return client
        if client is not None:
            self._drop_client(sc.name)
        client = self._dial(sc)
        self._clients[sc.name] = client
        return client

    def _dial(self, sc: ServerConfig) -> paramiko.SSHClient:
        routes = proxy_candidates(sc)
        cached = self._last_route.get(sc.name)
        if cached in routes:
            routes = [cached] + [r for r in routes if r != cached]

        reasons: list[str] = []
        for route in routes:
            sock = None
            client = None
            try:
                sock = self._build_socket(sc, route)
                client = paramiko.SSHClient()
                client.load_system_host_keys()
                client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                kwargs: dict = {
                    "hostname": sc.host,
                    "port": sc.port,
                    "username": sc.user,
                    "sock": sock,
                    "timeout": sc.connect_timeout_s,
                    "banner_timeout": sc.connect_timeout_s,
                    "auth_timeout": sc.connect_timeout_s,
                }
                if sc.auth == "key":
                    kwargs.update(
                        key_filename=sc.key,
                        passphrase=sc.key_pass,
                        look_for_keys=False,
                        allow_agent=False,
                    )
                elif sc.auth == "password":
                    kwargs.update(
                        password=sc.password,
                        look_for_keys=False,
                        allow_agent=False,
                    )
                else:
                    kwargs.update(allow_agent=True, look_for_keys=True)

                client.connect(**kwargs)
                transport = client.get_transport()
                if transport is not None:
                    transport.set_keepalive(_KEEPALIVE_S)
                self._last_route[sc.name] = route
                return client
            except Exception as exc:
                reason = self._scrub(_format_exc(exc))[:300]
                reasons.append(f"{route}: {reason}")
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass

        msg = f"failed to connect to server '{sc.name}': " + "; ".join(reasons)
        raise _PoolError(self._scrub(msg))

    def _build_socket(self, sc: ServerConfig, route: str) -> socket.socket:
        timeout = sc.connect_timeout_s
        if route == "direct":
            return socket.create_connection((sc.host, sc.port), timeout=timeout)

        parts = urlsplit(route)
        scheme = parts.scheme.lower()
        proxy_type = socks.SOCKS5 if scheme in ("socks5", "socks5h") else socks.HTTP
        sock = socks.socksocket()
        try:
            sock.set_proxy(proxy_type, parts.hostname, parts.port, rdns=True)
            sock.settimeout(timeout)
            sock.connect((sc.host, sc.port))
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise
        return sock

    @staticmethod
    def _open_channel(client: paramiko.SSHClient, timeout: float):
        # Same first step as SSHClient.exec_command (open_session), split out so a
        # failure here is known to happen before the command was sent and is safe
        # to retry on a fresh connection.
        try:
            transport = client.get_transport()
            if transport is None or not transport.is_active():
                raise _BeforeSendError("transport is not active")
            chan = transport.open_session(timeout=timeout)
        except _BeforeSendError:
            raise
        except Exception as exc:
            raise _BeforeSendError(_format_exc(exc)) from None
        try:
            chan.settimeout(timeout)
        except Exception:
            pass
        return chan

    @staticmethod
    def _safe_close_channel(chan) -> None:
        try:
            chan.close()
        except Exception:
            pass

    def _read_command_result(
        self,
        sc: ServerConfig,
        chan,
        timeout: float,
        start: float,
    ) -> dict:
        max_chars = sc.max_output_chars
        cap_bytes = max_chars * 4
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        stdout_overflow = False
        stderr_overflow = False
        timed_out = False
        exit_code: int | None = None
        deadline = start + timeout

        def append(buf: bytearray, chunk: bytes, overflow: bool) -> bool:
            if overflow:
                return True
            room = cap_bytes - len(buf)
            if room > 0:
                buf.extend(chunk[:room])
            return len(chunk) > max(room, 0)

        def drain() -> None:
            nonlocal stdout_overflow, stderr_overflow
            while chan.recv_ready():
                if time.monotonic() >= deadline and not chan.exit_status_ready():
                    return
                chunk = chan.recv(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                stdout_overflow = append(stdout_buf, chunk, stdout_overflow)
            while chan.recv_stderr_ready():
                if time.monotonic() >= deadline and not chan.exit_status_ready():
                    return
                chunk = chan.recv_stderr(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                stderr_overflow = append(stderr_buf, chunk, stderr_overflow)

        try:
            while True:
                drain()
                if chan.exit_status_ready():
                    drain()
                    exit_code = chan.recv_exit_status()
                    break
                if chan.closed or (
                    chan.eof_received
                    and not chan.recv_ready()
                    and not chan.recv_stderr_ready()
                ):
                    if chan.exit_status_ready():
                        exit_code = chan.recv_exit_status()
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                time.sleep(_POLL_INTERVAL_S)
        except Exception as exc:
            self._safe_close_channel(chan)
            self._drop_client(sc.name)
            stdout, tr_out = self._decode_stream(stdout_buf, stdout_overflow, max_chars)
            stderr, tr_err = self._decode_stream(stderr_buf, stderr_overflow, max_chars)
            msg = self._scrub(
                f"connection error on '{sc.name}' while running command: {_format_exc(exc)}"
            )
            return {
                "ok": False,
                "error": msg,
                "exit_code": None,
                "stdout": stdout,
                "stderr": stderr,
                "truncated": tr_out or tr_err,
                "duration_ms": int((time.monotonic() - start) * 1000),
            }

        stdout, tr_out = self._decode_stream(stdout_buf, stdout_overflow, max_chars)
        stderr, tr_err = self._decode_stream(stderr_buf, stderr_overflow, max_chars)
        truncated = tr_out or tr_err
        duration_ms = int((time.monotonic() - start) * 1000)

        if timed_out:
            self._safe_close_channel(chan)
            return {
                "ok": False,
                "error": f"command timed out after {timeout:g}s",
                "exit_code": None,
                "stdout": stdout,
                "stderr": stderr,
                "truncated": truncated,
                "duration_ms": duration_ms,
            }

        self._safe_close_channel(chan)
        return {
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "truncated": truncated,
            "duration_ms": duration_ms,
        }

    @staticmethod
    def _decode_stream(
        buf: bytearray, overflow: bool, max_chars: int
    ) -> tuple[str, bool]:
        text = bytes(buf).decode("utf-8", errors="replace")
        if len(text) > max_chars:
            text = text[:max_chars]
            overflow = True
        return text, overflow
