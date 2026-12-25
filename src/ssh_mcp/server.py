"""MCP server exposing pooled SSH operations as tools."""

from __future__ import annotations

import atexit
import threading
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from .config import load_config
from .pool import SshPool

INSTRUCTIONS = (
    "Local SSH proxy for agents. Credentials never leave this machine and are never "
    "shown to the agent. Connections are pooled per server and reused. Commands run "
    "in a fresh SSH exec channel (no TTY, so the working directory does not persist "
    "between calls)."
)

_pool: SshPool | None = None
_pool_lock = threading.Lock()


def _format_error(exc: BaseException) -> dict:
    text = str(exc).strip()
    name = type(exc).__name__
    return {"ok": False, "error": f"{name}: {text}" if text else name}


def _get_pool() -> SshPool:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = SshPool(load_config())
        return _pool


def reset_pool() -> None:
    """Drop the cached pool and close all of its connections."""
    global _pool
    with _pool_lock:
        pool, _pool = _pool, None
    if pool is not None:
        try:
            pool.close_all()
        except Exception:
            pass


atexit.register(reset_pool)


def _non_empty(value: object, name: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return f"'{name}' must be a non-empty string"
    return None


def build_server() -> MCPServer:
    """Create a fresh MCPServer with all ssh-mcp tools registered."""
    srv = MCPServer(name="ssh-mcp", instructions=INSTRUCTIONS)

    @srv.tool()
    def list_servers() -> dict:
        """List configured SSH servers with name, description and connection state."""
        try:
            servers = _get_pool().list_servers()
            return {"ok": True, "servers": servers}
        except Exception as exc:
            return _format_error(exc)

    @srv.tool()
    def run_command(server: str, command: str, timeout_s: float | None = None) -> dict:
        """Run a shell command on a server in a fresh exec channel (no TTY, cwd not persisted)."""
        for value, name in ((server, "server"), (command, "command")):
            problem = _non_empty(value, name)
            if problem:
                return {"ok": False, "error": problem}
        try:
            return _get_pool().run_command(server, command, timeout_s)
        except Exception as exc:
            return _format_error(exc)

    @srv.tool()
    def upload_file(server: str, local_path: str, remote_path: str) -> dict:
        """Upload a local file to a server over SFTP."""
        for value, name in (
            (server, "server"),
            (local_path, "local_path"),
            (remote_path, "remote_path"),
        ):
            problem = _non_empty(value, name)
            if problem:
                return {"ok": False, "error": problem}
        local = str(Path(local_path).expanduser())
        try:
            return _get_pool().upload_file(server, local, remote_path)
        except Exception as exc:
            return _format_error(exc)

    @srv.tool()
    def download_file(server: str, remote_path: str, local_path: str) -> dict:
        """Download a remote file from a server to a local path over SFTP."""
        for value, name in (
            (server, "server"),
            (remote_path, "remote_path"),
            (local_path, "local_path"),
        ):
            problem = _non_empty(value, name)
            if problem:
                return {"ok": False, "error": problem}
        local = str(Path(local_path).expanduser())
        try:
            return _get_pool().download_file(server, remote_path, local)
        except Exception as exc:
            return _format_error(exc)

    @srv.tool()
    def close_connection(server: str | None = None) -> dict:
        """Close the pooled connection for one server, or all servers when omitted."""
        if server is not None:
            problem = _non_empty(server, "server")
            if problem:
                return {"ok": False, "error": problem}
        try:
            return _get_pool().close_connection(server)
        except Exception as exc:
            return _format_error(exc)

    return srv
