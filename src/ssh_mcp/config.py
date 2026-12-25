"""Configuration loading and validation for ssh-mcp."""

from __future__ import annotations

import math
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_CONNECT_TIMEOUT_S = 15.0
DEFAULT_COMMAND_TIMEOUT_S = 60.0
DEFAULT_MAX_OUTPUT_CHARS = 100_000

_TOP_LEVEL_KEYS = {"defaults", "servers"}
_DEFAULTS_KEYS = {"connect_timeout_s", "command_timeout_s", "max_output_chars", "proxy"}
_SERVER_KEYS = {
    "name",
    "host",
    "port",
    "user",
    "auth",
    "key",
    "key_pass",
    "key_pass_env",
    "password",
    "password_env",
    "proxy",
    "description",
    "connect_timeout_s",
    "command_timeout_s",
    "max_output_chars",
}
_AUTH_MODES = {"key", "password", "agent"}
_PROXY_SCHEMES = {"socks5", "socks5h", "http"}


class ConfigError(Exception):
    """User-facing configuration problem."""


@dataclass(frozen=True)
class Defaults:
    connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S
    command_timeout_s: float = DEFAULT_COMMAND_TIMEOUT_S
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS
    proxy: str | None = None


@dataclass(frozen=True)
class ServerConfig:
    name: str
    host: str
    port: int
    user: str
    auth: str
    key: str | None
    key_pass: str | None
    password: str | None
    proxy: str
    description: str
    connect_timeout_s: float
    command_timeout_s: float
    max_output_chars: int
    default_proxy: str | None


@dataclass(frozen=True)
class Config:
    defaults: Defaults
    servers: dict[str, ServerConfig]


def default_config_path() -> Path:
    override = os.environ.get("SSH_MCP_CONFIG")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "ssh-mcp" / "config.toml"
    return Path.home() / ".config" / "ssh-mcp" / "config.toml"


def _positive_float(value: object, field: str, where: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ConfigError(f"{where}: {field} must be a positive number")
    return float(value)


def _positive_int(value: object, field: str, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"{where}: {field} must be a positive integer")
    return value


def _required_str(raw: dict, field: str, where: str) -> str:
    value = raw.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: '{field}' is required and must be a non-empty string")
    return value


def _optional_str(raw: dict, field: str, where: str) -> str | None:
    if field not in raw:
        return None
    value = raw[field]
    if not isinstance(value, str):
        raise ConfigError(f"{where}: '{field}' must be a string")
    return value


def _validate_proxy(value: object, where: str, *, allow_auto: bool) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where}: proxy must be a non-empty string")
    if value in ("auto", "direct"):
        if value == "auto" and not allow_auto:
            raise ConfigError(f"{where}: proxy 'auto' is not allowed here (use 'direct' or a proxy URL)")
        return value
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise ConfigError(f"{where}: invalid proxy URL {value!r}: {exc}") from None
    scheme = parts.scheme.lower()
    if scheme not in _PROXY_SCHEMES:
        raise ConfigError(
            f"{where}: invalid proxy URL {value!r}: scheme must be one of socks5, socks5h, http"
        )
    if not parts.hostname:
        raise ConfigError(f"{where}: invalid proxy URL {value!r}: missing host")
    if port is None or not (1 <= port <= 65535):
        raise ConfigError(f"{where}: invalid proxy URL {value!r}: missing or invalid port")
    return value


def _parse_defaults(raw: object) -> Defaults:
    if not isinstance(raw, dict):
        raise ConfigError("'defaults' must be a table")
    unknown = sorted(set(raw) - _DEFAULTS_KEYS)
    if unknown:
        raise ConfigError(f"defaults: unknown key(s): {', '.join(unknown)}")
    connect_timeout_s = DEFAULT_CONNECT_TIMEOUT_S
    if "connect_timeout_s" in raw:
        connect_timeout_s = _positive_float(raw["connect_timeout_s"], "connect_timeout_s", "defaults")
    command_timeout_s = DEFAULT_COMMAND_TIMEOUT_S
    if "command_timeout_s" in raw:
        command_timeout_s = _positive_float(raw["command_timeout_s"], "command_timeout_s", "defaults")
    max_output_chars = DEFAULT_MAX_OUTPUT_CHARS
    if "max_output_chars" in raw:
        max_output_chars = _positive_int(raw["max_output_chars"], "max_output_chars", "defaults")
    proxy: str | None = None
    if "proxy" in raw:
        proxy = _validate_proxy(raw["proxy"], "defaults", allow_auto=False)
    return Defaults(
        connect_timeout_s=connect_timeout_s,
        command_timeout_s=command_timeout_s,
        max_output_chars=max_output_chars,
        proxy=proxy,
    )


def _secret_from_env(env_name_field: str, raw: dict, where: str) -> str:
    env_name = raw[env_name_field]
    if not isinstance(env_name, str) or not env_name.strip():
        raise ConfigError(f"{where}: '{env_name_field}' must be a non-empty string")
    value = os.environ.get(env_name)
    if value is None:
        raise ConfigError(f"{where}: environment variable '{env_name}' (from {env_name_field}) is not set")
    return value


def _parse_server(raw: object, index: int, defaults: Defaults, config_dir: Path) -> ServerConfig:
    base_where = f"servers[{index}]"
    if not isinstance(raw, dict):
        raise ConfigError(f"{base_where}: must be a table")
    name = _required_str(raw, "name", base_where)
    where = f"server '{name}'"
    unknown = sorted(set(raw) - _SERVER_KEYS)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(unknown)}")

    host = _required_str(raw, "host", where)
    user = _required_str(raw, "user", where)

    port = raw.get("port", 22)
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ConfigError(f"{where}: 'port' must be an integer between 1 and 65535")

    auth = raw.get("auth", "agent")
    if not isinstance(auth, str) or auth not in _AUTH_MODES:
        raise ConfigError(f"{where}: 'auth' must be one of: {', '.join(sorted(_AUTH_MODES))}")

    description = raw.get("description", "")
    if not isinstance(description, str):
        raise ConfigError(f"{where}: 'description' must be a string")

    proxy = "auto"
    if "proxy" in raw:
        proxy = _validate_proxy(raw["proxy"], where, allow_auto=True)

    connect_timeout_s = defaults.connect_timeout_s
    if "connect_timeout_s" in raw:
        connect_timeout_s = _positive_float(raw["connect_timeout_s"], "connect_timeout_s", where)
    command_timeout_s = defaults.command_timeout_s
    if "command_timeout_s" in raw:
        command_timeout_s = _positive_float(raw["command_timeout_s"], "command_timeout_s", where)
    max_output_chars = defaults.max_output_chars
    if "max_output_chars" in raw:
        max_output_chars = _positive_int(raw["max_output_chars"], "max_output_chars", where)

    key: str | None = None
    key_pass: str | None = None
    password: str | None = None

    if auth == "key":
        raw_key = _required_str(raw, "key", where)
        key_path = Path(raw_key).expanduser()
        if not key_path.is_absolute():
            key_path = config_dir / key_path
        if not key_path.is_file():
            raise ConfigError(f"{where}: key file not found: {key_path}")
        key = str(key_path)
        direct_pass = _optional_str(raw, "key_pass", where)
        if direct_pass is not None:
            key_pass = direct_pass
        elif "key_pass_env" in raw:
            key_pass = _secret_from_env("key_pass_env", raw, where)
    elif auth == "password":
        direct_password = _optional_str(raw, "password", where)
        if direct_password is not None:
            password = direct_password
        elif "password_env" in raw:
            password = _secret_from_env("password_env", raw, where)
        else:
            raise ConfigError(
                f"{where}: auth='password' requires 'password' or 'password_env'"
            )
        if not password:
            raise ConfigError(f"{where}: password for auth='password' must not be empty")

    return ServerConfig(
        name=name,
        host=host,
        port=port,
        user=user,
        auth=auth,
        key=key,
        key_pass=key_pass,
        password=password,
        proxy=proxy,
        description=description,
        connect_timeout_s=connect_timeout_s,
        command_timeout_s=command_timeout_s,
        max_output_chars=max_output_chars,
        default_proxy=defaults.proxy,
    )


def load_config(path: str | Path | None = None) -> Config:
    config_path = Path(path).expanduser() if path is not None else default_config_path()
    try:
        raw_bytes = config_path.read_bytes()
    except FileNotFoundError:
        raise ConfigError(
            f"config file not found: {config_path} "
            "(copy config.example.toml to this path and edit it)"
        ) from None
    except OSError as exc:
        raise ConfigError(f"cannot read config file {config_path}: {exc}") from None
    try:
        data = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"invalid TOML in {config_path}: {exc}") from None

    unknown_top = sorted(set(data) - _TOP_LEVEL_KEYS)
    if unknown_top:
        raise ConfigError(f"unknown top-level key(s): {', '.join(unknown_top)}")

    defaults = _parse_defaults(data.get("defaults", {}))

    servers_raw = data.get("servers", [])
    if not isinstance(servers_raw, list):
        raise ConfigError("'servers' must be an array of tables ([[servers]])")

    resolved_dir = config_path.resolve().parent
    servers: dict[str, ServerConfig] = {}
    for index, item in enumerate(servers_raw):
        sc = _parse_server(item, index, defaults, resolved_dir)
        if sc.name in servers:
            raise ConfigError(f"duplicate server name: '{sc.name}'")
        servers[sc.name] = sc

    return Config(defaults=defaults, servers=servers)


def proxy_candidates(sc: ServerConfig) -> list[str]:
    """Return proxy route strings to try for a server, in order."""
    if sc.proxy == "direct":
        return ["direct"]
    if sc.proxy == "auto":
        raw_routes = []
        if sc.default_proxy and sc.default_proxy != "direct":
            raw_routes.append(sc.default_proxy)
        raw_routes.append("direct")
    else:
        raw_routes = [sc.proxy, "direct"]

    routes: list[str] = []
    for route in raw_routes:
        if route not in routes:
            routes.append(route)
    return routes
