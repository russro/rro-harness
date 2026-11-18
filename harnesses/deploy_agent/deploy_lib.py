"""Helpers for deploy_agent.sh: session naming, backend commands, briefing rendering.

CLI (called from bash):
    uv run python -m harnesses.deploy_agent.deploy_lib next-name <project> <role>
    uv run python -m harnesses.deploy_agent.deploy_lib cmd <backend> <first|continue> <model> <prompt> [workspace]
    uv run python -m harnesses.deploy_agent.deploy_lib briefing --session S --project P --role R \
        --backend B --model M --project-dir D --task-file F --out OUT
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from string import Template

from core import config

HERE = Path(__file__).resolve().parent
DEFAULT_TEMPLATE = HERE / "briefing_template.md"


# --- session naming --------------------------------------------------------

def next_session_name(prefix: str, project: str, role: str, existing: list[str]) -> str:
    """<prefix>-<project>-<role>-<n>, n = 1 + highest n seen in `existing`.

    `existing` must include both live tmux sessions AND past session state dirs:
    reusing a number after a kill overwrote the old session's briefing and logs.
    """
    base = f"{prefix}-{project}-{role}-"
    nums = [int(m.group(1)) for name in existing
            if (m := re.fullmatch(re.escape(base) + r"(\d+)", name))]
    return f"{base}{max(nums, default=0) + 1}"


def _live_tmux_sessions() -> list[str]:
    try:
        out = subprocess.run(["tmux", "ls", "-F", "#{session_name}"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return out.split()


def sessions_dir(cfg: dict | None = None) -> Path:
    return config.path("state_dir", "state", cfg) / "sessions"


# --- backend commands ------------------------------------------------------

def backend_command(backend: str, mode: str, model: str, prompt: str,
                    workspace: str = ".", cfg: dict | None = None) -> str:
    """Render `backends.<backend>.<mode>` into a shell-safe command line.

    The template is split into shell words first, then each word is formatted
    and quoted, so a prompt with quotes, $ or newlines stays one argument.
    """
    tpl = config.get(f"backends.{backend}.{mode}", cfg=cfg)
    if not tpl:
        raise KeyError(f"backends.{backend}.{mode} is not configured")
    vals = {"model": model, "prompt": prompt, "workspace": workspace}
    return " ".join(shlex.quote(word.format(**vals)) for word in shlex.split(tpl))


# --- briefing --------------------------------------------------------------

def render_briefing(*, session: str, project: str, role: str, backend: str, model: str,
                    project_dir: str, task: str, template: Path | None = None,
                    cfg: dict | None = None, now: datetime | None = None) -> str:
    """Fill the briefing template with the task plus the operational rules from config."""
    now = now or datetime.now(timezone.utc)
    port = config.get("bridge.port", 8443, cfg)
    tpl_path = template or config.path("deploy.briefing_template", str(DEFAULT_TEMPLATE), cfg)
    values = {
        "session": session,
        "project": project,
        "role": role,
        "backend": backend,
        "model": model,
        "project_dir": project_dir,
        "task": task.strip(),
        "date": now.strftime("%Y-%m-%d"),
        "tag": f"[{role} — {project}]",
        "bridge_url": f"http://127.0.0.1:{port}",
        "mem_cap": config.get("mem_guard.per_agent_max", "48G", cfg),
        "max_cpu_workers": config.get("deploy.max_cpu_workers", 4, cfg),
        "scratch_root": config.get("deploy.scratch_root", "~/scratch", cfg),
        "push_timeout": config.get("deploy.git_push_timeout_s", 30, cfg),
        "rroh_root": str(config.REPO_ROOT),
    }
    # safe_substitute leaves shell-style $VARS in code blocks alone.
    return Template(Path(tpl_path).read_text()).safe_substitute(values)


def pointer_prompt(briefing_path: Path) -> str:
    """Short launch prompt. Long inline prompts lose tasks (see README)."""
    return (f"Read your task briefing at {briefing_path} and carry out every deliverable in it. "
            "Follow its operational rules. When done, write the changelog it asks for.")


# --- CLI -------------------------------------------------------------------

def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="deploy_lib")
    sub = p.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser("next-name")
    n.add_argument("project")
    n.add_argument("role")

    c = sub.add_parser("cmd")
    c.add_argument("backend")
    c.add_argument("mode", choices=["first", "continue"])
    c.add_argument("model")
    c.add_argument("prompt")
    c.add_argument("workspace", nargs="?", default=".")

    b = sub.add_parser("briefing")
    for flag in ("session", "project", "role", "backend", "model", "project-dir", "task-file", "out"):
        b.add_argument(f"--{flag}", required=True)

    pp = sub.add_parser("pointer")
    pp.add_argument("briefing_path")

    a = p.parse_args(argv)
    if a.cmd == "next-name":
        prefix = config.get("deploy.session_prefix", "agt")
        sdir = sessions_dir()
        past = [d.name for d in sdir.iterdir()] if sdir.is_dir() else []
        print(next_session_name(prefix, a.project, a.role, _live_tmux_sessions() + past))
    elif a.cmd == "cmd":
        print(backend_command(a.backend, a.mode, a.model, a.prompt, a.workspace))
    elif a.cmd == "briefing":
        text = render_briefing(session=a.session, project=a.project, role=a.role,
                               backend=a.backend, model=a.model, project_dir=a.project_dir,
                               task=Path(a.task_file).read_text())
        Path(a.out).write_text(text)
        print(a.out)
    elif a.cmd == "pointer":
        print(pointer_prompt(Path(a.briefing_path)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
