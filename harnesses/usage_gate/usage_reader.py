"""Read the agent CLI's plan usage (5h / 7d windows), cache it, and decide run vs pause.

Sources are pluggable. A source returns a raw dict; a parser turns it into `Usage`.

  claude   Claude Code's OAuth usage endpoint (undocumented; same call the CLI's /usage makes).
  command  any shell command that prints JSON on stdout (another CLI's usage, a wrapper script).
  file     a JSON file some other process keeps fresh.

`command` and `file` accept either Claude's raw payload or the normalized shape
    {"five_hour_pct": 41, "seven_day_pct": 63, "five_hour_resets": "...", "seven_day_resets": "..."}
so another CLI only needs a 10-line script that prints that.

CLI (run from the repo root):
    uv run python harnesses/usage_gate/usage_reader.py show      # human summary
    uv run python harnesses/usage_gate/usage_reader.py json      # normalized JSON
    uv run python harnesses/usage_gate/usage_reader.py check [--pct 85] [--refresh]
        exit 0 = ok to run, 1 = paused; one line reason on stdout
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

if __package__ in (None, ""):  # run as a script: make `core` importable
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import config  # noqa: E402

CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_CREDENTIALS = Path("~/.claude/.credentials.json").expanduser()


# ---------------------------------------------------------------- model + parsing


@dataclass
class Usage:
    five_hour_pct: float | None = None
    seven_day_pct: float | None = None
    five_hour_resets: str = ""
    seven_day_resets: str = ""
    source: str = ""
    fetched_at: float = 0.0
    stale: bool = False  # True when the live fetch failed and this is the last good value

    def windows(self) -> list[tuple[str, float]]:
        return [(n, v) for n, v in (("5h", self.five_hour_pct), ("7d", self.seven_day_pct)) if v is not None]


def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_claude(data: dict) -> Usage:
    """Claude OAuth usage payload -> Usage.

    Two shapes exist. Legacy: top-level `five_hour` / `seven_day` objects with `utilization`.
    Newer: a `limits` list of {kind, group, percent, resets_at}; `weekly_all` is the 7d window,
    `weekly_scoped` entries are per-model weekly caps, and any non-weekly kind is the session
    (5h) window. Since 2026-10-31 the legacy `five_hour` field can be null while `limits` is
    populated, so `limits` wins and legacy is the fallback per window.
    """
    u = Usage(source="claude")
    for lim in data.get("limits") or []:
        kind, group = str(lim.get("kind") or ""), str(lim.get("group") or "")
        pct = _num(lim.get("percent"))
        if pct is None:
            continue
        if kind == "weekly_all" and u.seven_day_pct is None:
            u.seven_day_pct, u.seven_day_resets = pct, str(lim.get("resets_at") or "")
        # Check both group and kind: a weekly_scoped entry with no `group` must not count as 5h.
        elif "weekly" not in kind and group != "weekly" and u.five_hour_pct is None:
            u.five_hour_pct, u.five_hour_resets = pct, str(lim.get("resets_at") or "")
    for attr, key in (("five_hour", "five_hour"), ("seven_day", "seven_day")):
        if getattr(u, f"{attr}_pct") is None:
            legacy = data.get(key) or {}
            setattr(u, f"{attr}_pct", _num(legacy.get("utilization")))
            setattr(u, f"{attr}_resets", str(legacy.get("resets_at") or ""))
    return u


def parse_any(data: dict) -> Usage:
    """Normalized shape if present, else Claude's."""
    if "five_hour_pct" in data or "seven_day_pct" in data:
        return Usage(
            five_hour_pct=_num(data.get("five_hour_pct")),
            seven_day_pct=_num(data.get("seven_day_pct")),
            five_hour_resets=str(data.get("five_hour_resets") or ""),
            seven_day_resets=str(data.get("seven_day_resets") or ""),
        )
    return parse_claude(data)


# ---------------------------------------------------------------- sources


class UsageSource(Protocol):
    name: str

    def read(self) -> Usage: ...


class ClaudeOAuthSource:
    """Claude Code subscription usage. Polling hard gets 429s: keep the cache TTL >= 10 min."""

    name = "claude"

    def __init__(self, credentials: Path = CLAUDE_CREDENTIALS, url: str = CLAUDE_USAGE_URL):
        self.credentials, self.url = credentials, url

    def read(self) -> Usage:
        import httpx

        token = json.loads(self.credentials.read_text())["claudeAiOauth"]["accessToken"]
        r = httpx.get(
            self.url,
            headers={
                "Authorization": f"Bearer {token}",
                "anthropic-beta": "oauth-2025-04-20",
                "Accept": "application/json",
            },
            timeout=15,
        )
        r.raise_for_status()
        data = r.json()
        if "error" in data:
            raise RuntimeError(f"usage endpoint error: {data['error']}")
        u = parse_claude(data)
        u.source = self.name
        return u


class JsonSource:
    """JSON from a shell command's stdout, or from a file. The generic plug-in point."""

    def __init__(self, command: str = "", file: str | Path = "", timeout_s: float = 30):
        if bool(command) == bool(file):
            raise ValueError("JsonSource needs exactly one of command / file")
        self.command, self.file, self.timeout_s = command, Path(file).expanduser() if file else None, timeout_s
        self.name = f"command:{command}" if command else f"file:{self.file}"

    def read(self) -> Usage:
        if self.command:
            r = subprocess.run(shlex.split(self.command), capture_output=True, text=True, timeout=self.timeout_s)
            if r.returncode != 0:
                raise RuntimeError(f"usage command rc={r.returncode}: {r.stderr.strip()[:200]}")
            text = r.stdout
        else:
            text = self.file.read_text()
        # Tolerate log lines before/after the JSON object (uv, wrappers).
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end < start:
            raise ValueError("no JSON object in usage output")
        u = parse_any(json.loads(text[start : end + 1]))
        u.source = self.name
        return u


def source_from_config(cfg: dict | None = None) -> UsageSource:
    kind = config.get("usage_gate.source", "claude", cfg)
    if kind == "claude":
        return ClaudeOAuthSource()
    if kind == "command":
        return JsonSource(command=config.get("usage_gate.command", "", cfg))
    if kind == "file":
        return JsonSource(file=config.path("usage_gate.file", cfg=cfg))
    raise ValueError(f"unknown usage_gate.source {kind!r} (claude | command | file)")


# ---------------------------------------------------------------- cache


class CachedReader:
    """TTL cache in a JSON file so every cron tick doesn't hit the endpoint.

    On a failed fetch it returns the last good value marked stale, or None if there never was one.
    """

    def __init__(self, source: UsageSource, cache_path: Path, ttl_s: float, clock=time.time):
        self.source, self.cache_path, self.ttl_s, self.clock = source, Path(cache_path), ttl_s, clock

    def _load(self) -> Usage | None:
        try:
            return Usage(**json.loads(self.cache_path.read_text()))
        except (OSError, ValueError, TypeError):
            return None

    def _save(self, u: Usage) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(u)))
        tmp.replace(self.cache_path)

    def read(self, refresh: bool = False) -> Usage | None:
        cached = self._load()
        now = self.clock()
        if cached and not refresh and now - cached.fetched_at < self.ttl_s:
            return cached
        try:
            u = self.source.read()
        except Exception as e:  # network, auth, 429, bad JSON: fall back to last good value
            _log().warning(f"usage fetch from {self.source.name} failed: {e}")
            if cached:
                cached.stale = True
            return cached
        u.fetched_at, u.stale = now, False
        self._save(u)
        return u


# ---------------------------------------------------------------- gate


def decide(u: Usage | None, pause_at_pct: float, fail_open: bool = True) -> tuple[bool, str]:
    """(ok_to_run, reason). Pauses if any reported window is at/over the threshold."""
    if u is None or not u.windows():
        return fail_open, f"usage unknown ({'running' if fail_open else 'paused'}: fail_open={fail_open})"
    over = [(n, v) for n, v in u.windows() if v >= pause_at_pct]
    summary = " ".join(f"{n}:{v:.0f}%" for n, v in u.windows()) + (" (stale)" if u.stale else "")
    if over:
        n, v = max(over, key=lambda x: x[1])
        resets = u.five_hour_resets if n == "5h" else u.seven_day_resets
        return False, f"paused: {n} usage {v:.0f}% >= {pause_at_pct:g}%" + (f", resets {resets}" if resets else "") + f" [{summary}]"
    return True, f"ok: {summary} < {pause_at_pct:g}%"


def _log():
    from core.log import setup

    return setup("usage_gate")


def reader_from_config(cfg: dict | None = None) -> CachedReader:
    return CachedReader(
        source_from_config(cfg),
        cache_path=config.path("state_dir", "state", cfg) / "usage_cache.json",
        ttl_s=float(config.get("usage_gate.cache_ttl_s", 1800, cfg)),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["show", "json", "check"])
    ap.add_argument("--pct", type=float, help="override usage_gate.pause_at_pct")
    ap.add_argument("--refresh", action="store_true", help="ignore the cache TTL")
    a = ap.parse_args(argv)
    try:
        u = reader_from_config().read(refresh=a.refresh)
    except Exception as e:  # bad config / source: let decide() apply fail_open
        _log().error(f"usage reader setup failed: {e}")
        u = None
    if a.cmd == "json":
        print(json.dumps(asdict(u) if u else None))
        return 0 if u else 1
    if a.cmd == "show":
        if not u:
            print("usage: unknown")
            return 1
        for n, v in u.windows():
            resets = u.five_hour_resets if n == "5h" else u.seven_day_resets
            print(f"{n}: {v:.0f}%" + (f" (resets {resets})" if resets else ""))
        age = int(time.time() - u.fetched_at)
        print(f"source: {u.source}, fetched {age}s ago" + (", STALE" if u.stale else ""))
        return 0
    pct = a.pct if a.pct is not None else float(config.get("usage_gate.pause_at_pct", 90))
    ok, reason = decide(u, pct, bool(config.get("usage_gate.fail_open", True)))
    print(reason)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
