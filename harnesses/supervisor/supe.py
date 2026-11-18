"""Helpers for supervisor.sh: per-loop config, tick prompt assembly, last-tick record.

    supe.py env <name>                       → shell vars for the loop
    supe.py next-tick <name>                 → increments and prints the tick number
    supe.py prompt <name>                    → writes <loop_dir>/prompt.md, prints its path
    supe.py record <name> <rc> <secs> <log>  → writes <loop_dir>/last_tick.md
"""

from __future__ import annotations

import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root

from core import config  # noqa: E402

DEFAULTS = {
    "backend": "claude", "model": "opus", "timeout_min": 25, "usage_gate": True,
    "notify_on_success": False, "remove_cron_on_done": True, "last_tick_lines": 40,
}


def loop_cfg(name: str, cfg: dict | None = None) -> dict:
    loops = config.get("supervisor.loops", {}, cfg) or {}
    if name not in loops:
        raise KeyError(f"supervisor.loops.{name} is not configured")
    merged = {**DEFAULTS, **(config.get("supervisor.defaults", {}, cfg) or {}), **(loops[name] or {})}
    loop_dir = config.path("state_dir", "state", cfg) / "supervisor" / name
    merged["loop_dir"] = loop_dir
    merged["workdir"] = config.resolve_path(merged.get("workdir", "."))
    merged["prompt_file"] = config.resolve_path(merged["prompt_file"])
    merged["state_file"] = config.resolve_path(merged.get("state_file") or loop_dir / "state.md")
    return merged


def is_done(state_file: Path) -> bool:
    try:
        first = state_file.read_text().lstrip().splitlines()[0]
    except (OSError, IndexError):
        return False
    # exact match: "Done so far: ..." is a progress note, not a stop signal
    return first.strip() == "DONE"


def next_tick(loop_dir: Path) -> int:
    f = loop_dir / "tick"
    n = int(f.read_text().strip() or 0) + 1 if f.exists() else 1
    loop_dir.mkdir(parents=True, exist_ok=True)
    f.write_text(f"{n}\n")
    return n


def build_prompt(name: str, lc: dict, now: datetime | None = None) -> str:
    """Goals (prompt file) + state file + last tick + this tick's rules.

    The state file is re-read every tick on purpose: a change to the prompt file does not
    reach a tick that is already running, but anything appended to the state file reaches
    the next one.
    """
    now = now or datetime.now(timezone.utc)
    sf: Path = lc["state_file"]
    state = sf.read_text().strip() if sf.exists() else "(empty: this is the first tick)"
    last_f = lc["loop_dir"] / "last_tick.md"
    last = last_f.read_text().strip() if last_f.exists() else "(none)"
    tick = (lc["loop_dir"] / "tick").read_text().strip() if (lc["loop_dir"] / "tick").exists() else "?"
    return f"""{lc['prompt_file'].read_text().strip()}

---

## Your state file (your only memory between ticks): {sf}
{state}

## Last tick (written by the wrapper, not by you)
{last}

## This tick
- Supervisor: {name}. Tick {tick}. Time: {now.strftime('%Y-%m-%d %H:%M UTC')}.
- Working directory: {lc['workdir']}
- Hard limit: {lc['timeout_min']} min, then you are killed. Do one tick of work and exit.
  Never sleep or poll waiting for something; the next tick checks again.
- Before exiting, overwrite {sf} (under 60 lines): current status, what is running and
  where, decisions, and a "Next" list. Put DONE on the first line only when the stop
  condition in your instructions is met; that ends the loop.
"""


def record(lc: dict, rc: int, secs: int, log_file: Path, now: datetime | None = None) -> Path:
    now = now or datetime.now(timezone.utc)
    n = int(lc.get("last_tick_lines", 40))
    try:
        tail = log_file.read_text(errors="replace").splitlines()[-n:]
    except OSError:
        tail = []
    status = "TIMED OUT" if rc == 124 else ("ok" if rc == 0 else f"FAILED rc={rc}")
    out = lc["loop_dir"] / "last_tick.md"
    out.write_text(f"Ended {now.strftime('%Y-%m-%d %H:%M UTC')}, {status}, {secs // 60}m {secs % 60}s.\n"
                   "Output tail:\n" + "\n".join(tail) + "\n")
    return out


def shell_env(name: str, lc: dict) -> str:
    b = lambda v: "1" if v in (True, "true", "True", 1, "1", "yes") else "0"  # noqa: E731
    vals = {
        "LOOP_DIR": lc["loop_dir"], "WORKDIR": lc["workdir"], "STATE_FILE": lc["state_file"],
        "BACKEND": lc["backend"], "MODEL": lc["model"], "TIMEOUT_MIN": lc["timeout_min"],
        "USE_USAGE_GATE": b(lc["usage_gate"]), "NOTIFY_OK": b(lc["notify_on_success"]),
        "REMOVE_CRON": b(lc["remove_cron_on_done"]), "IS_DONE": b(is_done(lc["state_file"])),
    }
    return "\n".join(f"{k}={shlex.quote(str(v))}" for k, v in vals.items())


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, name = argv[0], argv[1]
    lc = loop_cfg(name)
    if cmd == "env":
        print(shell_env(name, lc))
    elif cmd == "next-tick":
        print(next_tick(lc["loop_dir"]))
    elif cmd == "prompt":
        p = lc["loop_dir"] / "prompt.md"
        p.write_text(build_prompt(name, lc))
        print(p)
    elif cmd == "record" and len(argv) == 5:
        print(record(lc, int(argv[2]), int(argv[3]), Path(argv[4])))
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
