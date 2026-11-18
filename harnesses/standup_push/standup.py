"""Assemble the daily standup input: facts only, no LLM.

    uv run python -m harnesses.standup_push.standup [--out FILE]

Sections: git activity (last N hours, per repo), running agents (tmux sessions with the
deploy prefix), repo hygiene / dirty lines, ideas + TODO heads, disk line.
Writes <state_dir>/standup/standup_<date>.md and prints its path. standup.sh then wakes
the manager with a pointer to it; the manager adds judgement and posts the report.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import time
from pathlib import Path

from core import config

DEFAULTS = {
    "hours": 24,
    "max_lines": 8,          # per section
    "todo_files": [],        # e.g. [~/my-workspace/TODO.md]
    "ideas_file": "",        # e.g. ~/my-workspace/IDEAS.md
    "disk_paths": ["~"],
    "disk_min_free_gb": 50,  # ⚠️ below this
    "chat_id": "",           # where the manager should post; "" = personal chat
}


def settings(cfg: dict | None = None) -> dict:
    return {**DEFAULTS, **(config.get("standup", {}, cfg) or {})}


def run(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def git_activity(repos: list[Path], hours: float, n: int) -> list[str]:
    lines = []
    for repo in repos:
        log = run("git", "-C", str(repo), "log", "--all", f"--since={hours:g} hours ago",
                  "--no-merges", "--format=%s").splitlines()
        if log:
            lines.append(f"- {repo.name}: {len(log)} commits; " + " | ".join(s[:70] for s in log[:3]))
    return lines[:n] or [f"- no commits in {hours:g}h"]


def running_agents(prefix: str) -> list[str]:
    fmt = "#{session_name} #{session_created}"
    now = time.time()
    out = []
    for ln in run("tmux", "ls", "-F", fmt).splitlines():
        name, _, created = ln.partition(" ")
        if name.startswith(prefix + "-"):
            age_h = (now - int(created or now)) / 3600
            out.append(f"- {name} ({age_h:.1f}h)")
    return out or ["- none"]


def file_head(path: str, n: int, label: str) -> list[str]:
    if not path:
        return []
    p = config.resolve_path(path)
    if not p.is_file():
        return [f"- {label}: {p.name} missing"]
    body = [ln for ln in p.read_text(errors="replace").splitlines() if ln.strip() and not ln.startswith("#")]
    return [f"{label} ({p.name}, {len(body)} lines; top {min(n, len(body))}):"] + [f"  {ln[:120]}" for ln in body[:n]]


def disk_line(paths: list[str], min_free_gb: float) -> str:
    parts = []
    for raw in paths:
        p = config.resolve_path(raw)
        if not p.exists():
            continue
        u = shutil.disk_usage(p)
        free = u.free / 1024**3
        flag = "⚠️ " if free < min_free_gb else ""
        parts.append(f"{flag}{raw} {free:.0f}G free ({100 * u.used / u.total:.0f}% used)")
    return "disk: " + " · ".join(parts) if parts else "disk: (no paths)"


def hygiene_lines(repos: list[Path]) -> list[str]:
    from harnesses.repo_hygiene import hygiene
    _, lines = hygiene.check(repos, hygiene.settings())
    return [ln for ln in lines if not ln.startswith("  ")]


def assemble(repos: list[Path], s: dict, prefix: str, today: str) -> str:
    n = s["max_lines"]
    sec = [f"# Standup input {today}", "",
           f"## Git activity (last {s['hours']}h)", *git_activity(repos, s["hours"], n), "",
           "## Running agents", *running_agents(prefix)[:n], "",
           "## Repo hygiene", *hygiene_lines(repos)[:n], ""]
    todo = [ln for f in s["todo_files"] for ln in file_head(f, n, "TODO")]
    ideas = file_head(s["ideas_file"], n, "Ideas")
    if todo or ideas:
        sec += ["## TODO / ideas", *todo, *ideas, ""]
    sec += ["## Disk", disk_line(s["disk_paths"], s["disk_min_free_gb"]), ""]
    return "\n".join(sec)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path)
    ap.add_argument("repos", nargs="*", type=Path)
    a = ap.parse_args(argv)
    from core.log import setup
    from harnesses.repo_hygiene.hygiene import default_repos
    log = setup("standup")
    s = settings()
    today = time.strftime("%Y-%m-%d")
    repos = [r.expanduser().resolve() for r in a.repos] or default_repos()
    text = assemble(repos, s, config.get("deploy.session_prefix", "agt"), today)
    out = a.out or config.path("state_dir") / "standup" / f"standup_{today}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    log.info(f"wrote {out} ({len(text)} chars, {len(repos)} repos)")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
