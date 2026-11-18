"""Config loader shared by every Python module and (via `env`) every shell script.

Resolution order: $RROH_CONFIG, then ./config.yaml, then ./config.example.yaml.
Secrets come from the environment / .env (see .env.example), never from YAML.

CLI:
    uv run python -m core.config get bridge.port
    eval "$(uv run python -m core.config env)"   # exports RROH_* vars for bash
"""

from __future__ import annotations

import os
import shlex
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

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


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env loader: KEY=VALUE lines, existing env wins."""
    path = path or REPO_ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        os.environ.setdefault(key.strip(), val.strip().strip("'\""))


def config_path() -> Path:
    if env := os.environ.get("RROH_CONFIG"):
        return Path(env).expanduser()
    local = REPO_ROOT / "config.yaml"
    return local if local.exists() else REPO_ROOT / "config.example.yaml"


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
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
