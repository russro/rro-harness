"""Config loader shared by every Python module and (via `env`) every shell script.

Resolution order: $RROH_CONFIG, then ./config.yaml, then ./config.example.yaml
(with a warning: the example is a template, not a working config).
Secrets come from .env (see .env.example), never from YAML. A key set in .env wins
over the same key in the process environment, in Python and in bash (core/lib.sh).

CLI:
    uv run python -m core.config get bridge.port
    eval "$(uv run python -m core.config env)"   # exports RROH_* vars for bash
    uv run python -m core.config ensure-token    # add BRIDGE_TOKEN to .env if missing
"""

from __future__ import annotations

import os
import secrets
import shlex
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from loguru import logger

REPO_ROOT = Path(__file__).resolve().parent.parent

# Keys exported to shell as RROH_<UPPER_SNAKE>. Paths are resolved to absolute.
_SHELL_KEYS = {
    "workspace": "workspace",
    "state_dir": "state_dir",
    "log_dir": "log_dir",
    "bot.username": "bot_username",
    "bridge.port": "bridge_port",
    "backup.port": "backup_port",
    "manager.tmux_session": "manager_session",
    "manager.backup_tmux_session": "backup_manager_session",
    "manager.bridge_tmux_session": "bridge_session",
    "watchdog.tmux_session": "watchdog_session",
    "watchdog.check_interval_s": "watchdog_interval",
    "watchdog.stale_after_s": "watchdog_stale_after",
    "watchdog.backoff_base_s": "watchdog_backoff_base",
    "watchdog.backoff_max_s": "watchdog_backoff_max",
    "watchdog.max_restarts": "watchdog_max_restarts",
    "deploy.session_prefix": "session_prefix",
    "deploy.projects_root": "projects_root",
    "deploy.default_backend": "default_backend",
    "deploy.default_model": "default_model",
    "deploy.notify_start": "deploy_notify_start",
    "deploy.exit_tail_lines": "deploy_exit_tail",
    "deploy.launch_prefix": "deploy_launch_prefix",
    "usage_gate.pause_at_pct": "usage_pause_pct",
    "mem_guard.slice": "mem_slice",
    "mem_guard.total_max": "mem_total_max",
    "mem_guard.per_agent_max": "mem_per_agent_max",
}
_PATH_KEYS = {"workspace", "state_dir", "log_dir", "deploy.projects_root"}


# key -> ".env" for every key the last load_dotenv() set from the file
_dotenv_keys: set[str] = set()


def env_file() -> Path:
    """$RROH_ENV_FILE (tests point it at a scratch file), else <repo>/.env."""
    return Path(os.environ.get("RROH_ENV_FILE") or REPO_ROOT / ".env").expanduser()


def parse_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        out[key.strip()] = val.strip().strip("'\"")
    return out


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env loader: KEY=VALUE lines. .env wins over the existing environment,
    matching `set -a; source .env` in core/lib.sh. Empty values don't clobber."""
    for key, val in parse_dotenv(path or env_file()).items():
        if val:
            os.environ[key] = val
            _dotenv_keys.add(key)


def secret_source(key: str) -> str:
    """Where a secret came from, for the startup log: '.env', 'environment' or 'unset'."""
    if key in _dotenv_keys:
        return ".env"
    return "environment" if os.environ.get(key) else "unset"


def bridge_url(backup: bool = False, cfg: dict | None = None) -> str:
    """The one place the bridge URL is derived: bridge.port (backup.port) on localhost.
    $TELEGRAM_BRIDGE_URL overrides it for the primary; the manager loop sets it for the
    agent CLIs it spawns so their MCP servers reach the right (primary/backup) bridge."""
    if not backup and (env := os.environ.get("TELEGRAM_BRIDGE_URL")):
        return env.rstrip("/")
    port = get("backup.port" if backup else "bridge.port", 8444 if backup else 8443, cfg)
    return f"http://127.0.0.1:{port}"


def private_dir(path: Path) -> Path:
    """Create `path` (and parents) and make the leaf 0700: runtime dirs hold chat history,
    prompts and logs that other local users must not read. Pre-existing dirs from older runs
    are tightened too, except $HOME itself."""
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.resolve() != Path.home().resolve():
        try:
            path.chmod(0o700)
        except OSError:
            pass  # not ours; leave it
    return path


def bridge_token() -> str:
    load_dotenv()
    return os.environ.get("BRIDGE_TOKEN", "")


def bridge_headers() -> dict[str, str]:
    """Authorization header for the bridge HTTP API (empty if no token is configured)."""
    token = bridge_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


def ensure_bridge_token(path: Path | None = None) -> bool:
    """Give .env a random BRIDGE_TOKEN if it has none (filling an empty `BRIDGE_TOKEN=` line
    in place, else appending). .env ends up 0600 either way. Returns True if one was added."""
    path = path or env_file()
    # Create owner-only from the start; tighten an existing file even if nothing changes.
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
    path.chmod(0o600)
    if parse_dotenv(path).get("BRIDGE_TOKEN"):
        return False
    line = f"BRIDGE_TOKEN={secrets.token_urlsafe(32)}"
    lines = path.read_text().splitlines()
    for i, old in enumerate(lines):
        if old.strip().partition("=")[0].strip() == "BRIDGE_TOKEN":
            lines[i] = line
            break
    else:
        lines.append(line)
    with open(path, "w") as f:  # truncating an existing file keeps its 0600 mode
        f.write("\n".join(lines) + "\n")
    return True


def config_path() -> Path:
    if env := os.environ.get("RROH_CONFIG"):
        return Path(env).expanduser()
    local = REPO_ROOT / "config.yaml"
    if local.exists():
        return local
    _warn_example()
    return REPO_ROOT / "config.example.yaml"


@lru_cache(maxsize=1)
def _warn_example() -> None:
    logger.bind(component="config").warning("no config.yaml: using config.example.yaml (workspace ~/my-workspace). "
                   "Copy it to config.yaml and edit, or set $RROH_CONFIG.")


@lru_cache(maxsize=4)
def _load(path: str) -> dict:
    with open(path) as f:
        return yaml.safe_load(f) or {}


def load(path: Path | None = None) -> dict:
    return _load(str(path or config_path()))


def get(key: str, default: Any = None, cfg: dict | None = None) -> Any:
    """Dotted lookup: get("bridge.port")."""
    node: Any = cfg if cfg is not None else load()
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def resolve_path(value: str | Path) -> Path:
    """Expand ~ and make relative paths relative to the repo root."""
    p = Path(str(value)).expanduser()
    return p if p.is_absolute() else REPO_ROOT / p


def path(key: str, default: str | None = None, cfg: dict | None = None) -> Path:
    val = get(key, default, cfg)
    if val is None:
        raise KeyError(f"config key {key!r} is not set")
    return resolve_path(val)


def shell_exports(cfg: dict | None = None) -> str:
    lines = [f"export RROH_ROOT={shlex.quote(str(REPO_ROOT))}"]
    for key, name in _SHELL_KEYS.items():
        val = get(key, cfg=cfg)
        if val is None:
            continue
        if key in _PATH_KEYS:
            val = resolve_path(val)
        lines.append(f"export RROH_{name.upper()}={shlex.quote(str(val))}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "get":
        val = get(argv[1])
        if val is None:
            return 1
        print(val if not isinstance(val, (dict, list)) else yaml.safe_dump(val).strip())
        return 0
    if argv and argv[0] == "env":
        print(shell_exports())
        return 0
    if argv and argv[0] == "ensure-token":
        added = ensure_bridge_token()
        print(f"BRIDGE_TOKEN {'added to' if added else 'already in'} {env_file()}", file=sys.stderr)
        return 0
    if argv and argv[0] == "bridge-url":
        print(bridge_url(backup="--backup" in argv))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
