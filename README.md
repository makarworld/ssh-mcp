# ssh-mcp

Local stdio [MCP](https://modelcontextprotocol.io) server that lets an agent run SSH commands and transfer files on servers you configure **without ever seeing host, username, or credentials**. Connections are pooled: one persistent SSH client per server, keepalive, lazy reconnect on the next call. When a proxy route fails, it falls back between direct and a socks5/http proxy automatically.

## Features

- TOML server profiles with one persistent pooled SSH connection per server (keepalive, auto-reconnect).
- Auth modes: `key` (with optional passphrase), `password`, or `agent` (ssh-agent / default keys).
- Per-server routing: `direct`, `auto` (try `defaults.proxy`, then direct), or an explicit `socks5://`, `socks5h://`, `http://` proxy. The last working route is cached per server and tried first next time.
- Output cap (`max_output_chars`) with a `truncated` flag, and per-command timeout.
- SFTP upload and download.
- Credentials stay local: tools expose only configured names/descriptions, and password/passphrase strings are scrubbed from error messages.

## Install

Python 3.11+.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -e .
```

Run with the installed entry point or as a module:

```bash
ssh-mcp
python -m ssh_mcp
```

Both start the stdio MCP server.

## Configuration

Copy `config.example.toml` to one of:

- Windows: `%APPDATA%\ssh-mcp\config.toml`
- Linux/macOS: `~/.config/ssh-mcp/config.toml`

Set `SSH_MCP_CONFIG=/path/to/config.toml` to use another location.

Minimal example:

```toml
[defaults]
connect_timeout_s = 15
command_timeout_s = 60
max_output_chars = 100000
# proxy = "socks5://127.0.0.1:10809"   # default route for servers using proxy = "auto"

[[servers]]
name = "prod"
host = "prod.example.com"
user = "deploy"
auth = "key"
key = "~/.ssh/id_ed25519"
description = "production app server"

[[servers]]
name = "staging"
host = "staging.example.com"
user = "deploy"
auth = "password"
password_env = "STAGING_SSH_PASSWORD"
proxy = "auto"
description = "staging box"
```

- `[defaults]` accepts `connect_timeout_s`, `command_timeout_s`, `max_output_chars`, and `proxy` (`direct` or a proxy URL, not `auto`).
- Per-server overrides: `port` (default 22), `auth` (default `agent`), `proxy` (default `auto`), `description`, and the same timeout/output keys as defaults.
- Prefer secret env vars: `password_env` names the env var holding the password; `key_pass_env` names the env var holding the key passphrase. Direct `password` / `key_pass` fields also work.
- Relative `key` paths are resolved relative to the config file's directory.
- `auto` routing tries `defaults.proxy` when set (and not `direct`), then `direct`. An explicit proxy URL tries that proxy, then `direct`.
- Tool output never includes `host`, `user`, passwords, or key paths. `list_servers` returns only `name`, `description`, and `connected`.

## MCP client registration

Use an absolute path to the executable from your virtualenv.

Cursor (`~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "ssh-mcp": {
      "command": "/abs/path/ssh-mcp/.venv/bin/ssh-mcp",
      "args": []
    }
  }
}
```

On Windows, use `C:\\abs\\path\\ssh-mcp\\.venv\\Scripts\\ssh-mcp.exe`.

opencode (`opencode.json`):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "ssh-mcp": {
      "type": "local",
      "command": ["/abs/path/ssh-mcp/.venv/bin/ssh-mcp"]
    }
  }
}
```

Claude Code:

```bash
claude mcp add ssh-mcp -- /abs/path/ssh-mcp/.venv/bin/ssh-mcp
# Windows: claude mcp add ssh-mcp -- C:\abs\path\ssh-mcp\.venv\Scripts\ssh-mcp.exe
```

## Tools

| Tool | Arguments | Result |
|------|-----------|--------|
| `list_servers` | none | `{"ok": true, "servers": [{"name", "description", "connected"}]}` |
| `run_command` | `server`, `command`, optional `timeout_s` | `{"ok", "exit_code", "stdout", "stderr", "truncated", "duration_ms"}` |
| `upload_file` | `server`, `local_path`, `remote_path` | `{"ok", "bytes", "local_path", "remote_path"}` |
| `download_file` | `server`, `remote_path`, `local_path` | `{"ok", "bytes", "local_path", "remote_path"}` |
| `close_connection` | optional `server` | `{"ok": true, "closed": [names...]}` |

On failure, results contain `{"ok": false, "error": "..."}`. `run_command` sets `ok` to false for a non-zero exit code or a timeout; timeouts also return partial fields and an error containing `timed out`. `timeout_s` defaults to the server's `command_timeout_s`. Output larger than `max_output_chars` is truncated and `truncated` is true. `local_path` in SFTP tools refers to the machine running `ssh-mcp`.

## How pooling and routing work

- Each configured server gets one `paramiko.SSHClient` created lazily and reused across calls. Keepalive is set to 30 seconds; if the transport is inactive, the next call dials again.
- Commands run in a fresh non-interactive exec channel (no TTY), so the working directory does not persist between calls.
- If opening a channel fails before the command is sent, the pool reconnects once and retries. If the command was already sent, it is never retried, avoiding double execution.
- Proxy routes come from one of `direct`, `auto`, or an explicit `socks5://` / `socks5h://` / `http://` URL. Failed routes fall through to the next candidate; the last successful route is cached per server and tried first on the next dial.
- `close_connection` drops the pooled client for one server, or for all servers when `server` is omitted.

## Security notes

- An agent with access to these tools gets a shell on every configured server with the configured account. That is the same power as SSH access to those accounts; use dedicated, least-privilege accounts and keys.
- The config file contains SSH credentials. Keep it out of repositories (`.gitignore` covers `config.toml`, `*.local.toml`, and `.env`) and restrict its filesystem permissions.
- Tool calls cannot read the config file or list server credentials; only configured names and descriptions are exposed.
- Host keys are checked against the system `known_hosts` (`load_system_host_keys()`), with Paramiko's `AutoAddPolicy` accepting unknown hosts on first connect. Add known fingerprints to `known_hosts` if you want strict verification of first connections.
- No TUI or interactive sessions are supported, and the remote working directory is not preserved between commands.
- SFTP upload/download can read and write local paths accessible to the `ssh-mcp` process.

## Agent skill

`skills/ssh-mcp/SKILL.md` is an always-on skill for coding agents: use MCP `ssh-mcp` for every SSH/VPS task instead of ad-hoc paramiko/ssh scripts. Copy it to `~/.claude/skills/ssh-mcp/SKILL.md` and add an always-on rule (see your agent's rules/skills directory).

## Development

Tests use only the standard library `unittest` with fake Paramiko/socket objects; no real network connections, SSH servers, or secrets are needed.

```bash
python -m unittest discover -s tests -v
ruff check .
```

CI runs `ruff check .` and the unittest suite on Python 3.12 for pushes and pull requests.
