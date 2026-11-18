"""Catch agent artifacts in git and report uncommitted work across managed repos.

    uv run python -m harnesses.repo_hygiene.hygiene [--fix-ignore] [--hours 24] [repo ...]

Default repos: every git repo directly under deploy.projects_root.
Prints FAIL / WARN / FIXED / DIRTY lines. Exit 1 if any repo tracks an artifact,
else 0. The dirty report never changes the exit code. --fix-ignore only appends to
.gitignore; it never untracks or deletes (do `git rm -r --cached <path>` yourself).
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from core import config

DEFAULTS = {
    # tracked paths matching these fail the check
    "bad_patterns": [
        r"(^|/)\.agent-sessions/",
        r"(^|/)__pycache__/", r"\.pyc$",
        r"(^|/)nohup\.out$",
        r"(^|/)logs/streams/", r"\.stream\.jsonl$",
        r"(^|/)[^/]*\.log$",
        r"(^|/)settings\.local\.json$", r"(^|/)CLAUDE\.local\.md$",
        r"(^|/)\.DS_Store$",
    ],
    # tracked paths matching these only warn (some repos keep briefings on purpose)
    "warn_patterns": [r"^TASK_BRIEFING[^/]*\.md$"],
    "ignore_lines": [".agent-sessions/", "TASK_BRIEFING*.md", "nohup.out", "logs/streams/", "*.log",
                     ".claude/settings.local.json", "CLAUDE.local.md", "__pycache__/", "*.pyc", ".DS_Store"],
    "stale_hours": 24,
    "owners": {},   # repo name → [[glob, owner], ...] for the dirty report
}


def settings(cfg: dict | None = None) -> dict:
    return {**DEFAULTS, **(config.get("repo_hygiene", {}, cfg) or {})}


def git(repo: Path, *args: str) -> str:
    # GIT_OPTIONAL_LOCKS=0: read-only audit must not take index.lock while agents commit
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True,
                          env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}).stdout


def tracked_artifacts(repo: Path, patterns: list[str]) -> list[str]:
    rx = re.compile("|".join(f"(?:{p})" for p in patterns))
    return [p for p in git(repo, "ls-files", "-z").split("\0") if p and rx.search(p)]


def fix_ignore(repo: Path, lines: list[str]) -> list[str]:
    gi = repo / ".gitignore"
    have = set(gi.read_text().splitlines()) if gi.exists() else set()
    missing = [ln for ln in lines if ln not in have]
    if missing:
        with gi.open("a") as f:
            f.write("\n# agent harness artifacts\n" + "\n".join(missing) + "\n")
    return missing


@dataclass
class Dirty:
    repo: str
    stale: list[tuple[str, str]] = field(default_factory=list)      # (path, owner)
    untracked: list[tuple[str, str]] = field(default_factory=list)


def status_entries(repo: Path) -> list[tuple[str, str]]:
    out = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    entries, parts = [], iter(out.split("\0"))
    for rec in parts:
        if not rec:
            continue
        xy, path = rec[:2], rec[3:]
        if "R" in xy or "C" in xy:
            next(parts, None)  # rename/copy: source path follows
        entries.append((xy, path))
    return entries


def owner_of(path: str, rules: list) -> str:
    return next((who for pat, who in rules if fnmatch.fnmatch(path, pat)), "?")


def dirty(repo: Path, hours: float, rules: list | None = None, now: float | None = None) -> Dirty:
    """Tracked edits older than `hours` and untracked non-ignored files. Fresh edits are
    left out: an agent is probably still working on them."""
    now = time.time() if now is None else now
    d = Dirty(repo.name)
    for xy, path in status_entries(repo):
        who = owner_of(path, rules or [])
        if xy == "??":
            d.untracked.append((path, who))
            continue
        p = repo / path
        mtime = p.lstat().st_mtime if p.exists() or p.is_symlink() else 0.0  # deleted → stale
        if now - mtime > hours * 3600:
            d.stale.append((path, who))
    return d


def format_dirty(d: Dirty, hours: float, n: int = 3) -> list[str]:
    if not d.stale and not d.untracked:
        return []
    by = lambda items: ", ".join(f"{w} {k}" for w, k in Counter(w for _, w in items).most_common())  # noqa: E731
    head = f"DIRTY {d.repo}: {len(d.stale)} modified >{hours:g}h"
    head += f" ({by(d.stale)})" if d.stale else ""
    head += f"; {len(d.untracked)} untracked" + (f" ({by(d.untracked)})" if d.untracked else "")
    lines = [head] + [f"  M {p} [{w}]" for p, w in d.stale[:n]]
    top = Counter(str(Path(p).parent) for p, _ in d.untracked).most_common(n)
    lines += [f"  ?? {par if par != '.' else '(root)'}/ ({k})" for par, k in top]
    return lines


def default_repos() -> list[Path]:
    root = config.path("deploy.projects_root", "~/projects")
    return sorted(d for d in root.iterdir() if (d / ".git").exists()) if root.is_dir() else []


def check(repos: list[Path], cfg: dict, fix: bool = False, hours: float | None = None) -> tuple[int, list[str]]:
    hours = cfg["stale_hours"] if hours is None else hours
    out, status, clean = [], 0, 0
    for repo in repos:
        try:
            bad = tracked_artifacts(repo, cfg["bad_patterns"])
            warn = tracked_artifacts(repo, cfg["warn_patterns"])
        except subprocess.CalledProcessError as e:
            out.append(f"SKIP {repo.name}: {e.stderr.strip()[:120]}")
            continue
        if bad:
            status = 1
            out.append(f"FAIL {repo.name}: {len(bad)} tracked artifacts (fix: git rm -r --cached <path>)")
            out += sorted({"  " + "/".join(p.split("/")[:2]) for p in bad})[:10]
        if warn:
            out.append(f"WARN {repo.name}: root briefings tracked: {' '.join(warn)}")
        if fix and (added := fix_ignore(repo, cfg["ignore_lines"])):
            out.append(f"FIXED {repo.name}: .gitignore += {' '.join(added)} (uncommitted)")
        lines = format_dirty(dirty(repo, hours, cfg["owners"].get(repo.name, [])), hours)
        out += lines
        clean += not lines and not bad
    if status == 0:
        out.append(f"OK: no tracked agent artifacts in {len(repos)} repos")
    out.append(f"dirty-check: {clean}/{len(repos)} repos clean")
    return status, out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repos", nargs="*", type=Path)
    ap.add_argument("--fix-ignore", action="store_true")
    ap.add_argument("--hours", type=float)
    a = ap.parse_args(argv)
    from core.log import setup
    log = setup("repo_hygiene")
    repos = [r.expanduser().resolve() for r in a.repos] or default_repos()
    status, lines = check(repos, settings(), a.fix_ignore, a.hours)
    print("\n".join(lines))
    log.info(f"status={status} " + " | ".join(ln for ln in lines if not ln.startswith("  ")))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
