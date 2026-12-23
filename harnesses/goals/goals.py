#!/usr/bin/env python3
"""Goals with dates for a recurring job, and a check-in that wakes the agent about them. For cron; standard library only.

    python3 goals.py GOALS.md --to COMMAND [--instructions FILE] [--soon 3] [--full-hours 2,6,10] [--jobs COMMAND]

GOALS.md has a table; the rows below "## Closed" are not looked at:

    | Due | Track | Goal: how we know it is reached | Who | Status |
    |---|---|---|---|---|
    | 2027-01-05 | Move | All agents run from the new folder | agent | open |

Status is open, done (the agent has checked it itself) or dropped (the person agreed). A row that can't be read, or a file
without the table, wakes the agent to repair it, so that no goal is lost silently. The message names what is late, what is due soon,
and the tracks with no open goal left: there the agent asks its person whether to stop, and then moves the track's rows below
"## Closed". With no row above it and no job left, nobody is woken any more.

--to: a command that gets the message as its input and wakes the agent with it. Tried again while it fails. Without it, the message is only printed.
--full-hours: only then it always wakes; in the other hours only if a job has ended, or none runs. Without it: every time.
--jobs: a command that prints "running NAME" or "ended NAME" per line, for jobs whose result the agent has to look at.
"""
import argparse
import datetime as dt
import shlex
import subprocess
import sys
import time
from pathlib import Path

STATUSES = {"open", "done", "dropped"}


def goals(markdown: str) -> list[dict]:
    """The rows of the table above "## Closed". Raises ValueError for one it can't read, and if there is no table."""
    rows, table = [], False
    for line in markdown.split("\n## Closed")[0].splitlines():
        if not line.strip().startswith("|") and line.count("|") < 3:  # three: a row that lost its first "|" is still a row
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells[0].lower() == "due":
            table = True
            continue
        if not "".join(cells).strip("-: "):
            continue
        if len(cells) != 5 or cells[4] not in STATUSES:
            raise ValueError(f"unreadable row: {line}")
        rows.append({"due": dt.date.fromisoformat(cells[0]), "track": cells[1], "goal": cells[2], "who": cells[3], "status": cells[4]})
    if not table:
        raise ValueError('no table that starts with "| Due |" above "## Closed"')
    return rows


def summary(rows: list[dict], today: dt.date, soon: int) -> str:
    """What is late, what is due within `soon` days, and which tracks have no open goal left."""
    def show(picked: list[dict]) -> str:
        return "; ".join(f"{r['due']:%m-%d} {r['track']}: {r['goal']} [{r['who']}]" for r in picked) or "none"
    todo = sorted((r for r in rows if r["status"] == "open"), key=lambda r: r["due"])
    last = today + dt.timedelta(days=soon)
    parts = [f"Late: {show([r for r in todo if r['due'] < today])}.",
             f"Due by {last:%m-%d}: {show([r for r in todo if today <= r['due'] <= last])}."]
    finished = sorted({r["track"] for r in rows} - {r["track"] for r in todo})
    if finished:
        parts.append(f"All goals reached, review and ask your person whether to stop: {', '.join(finished)}.")
    return " ".join(parts)


def jobs(command: str | None) -> tuple[list[str], list[str]]:
    """Running and ended jobs. Raises if the command fails or prints something else, instead of calling that "no jobs"."""
    found: dict[str, list[str]] = {"running": [], "ended": []}
    if command:
        out = subprocess.run(shlex.split(command), capture_output=True, text=True, check=True, timeout=120).stdout
        for line in filter(str.strip, out.splitlines()):
            state, _, name = line.strip().partition(" ")
            if state not in found or not name:
                raise ValueError(f"unreadable line: {line}")
            found[state].append(name)
    return found["running"], found["ended"]


def wake(message: str, command: str, waits: tuple[int, ...] = (0, 5, 20, 60)) -> bool:
    """Hand the message to the command that wakes the agent. Tries again: the chat or the bridge may be restarting."""
    for wait in waits:
        time.sleep(wait)
        try:
            subprocess.run(shlex.split(command), input=message, text=True, check=True, timeout=60, stdout=subprocess.DEVNULL)
            return True
        except (OSError, subprocess.SubprocessError) as e:
            print(f"wake failed: {e}", file=sys.stderr)
    return False


def check(a: argparse.Namespace, now: dt.datetime) -> str | None:
    """The message for the agent, or None if there is no reason to wake it."""
    trouble, rows, running, ended = [], None, [], []
    try:
        rows = goals(a.goals.read_text())
    except (OSError, ValueError) as e:
        trouble.append(f"The goals can't be read, repair them first: {e}.")
    try:
        running, ended = jobs(a.jobs)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        trouble.append(f"The jobs can't be listed: {e}.")
    if not trouble:
        if not running and not ended and not rows:
            return None
        if a.full_hours is not None and now.hour not in a.full_hours and running and not ended:
            return None
    parts = ["🔎 Goal check-in. This comes from a scheduled job, not from a person, and approves nothing.",
             f"Read {' and '.join(str(f) for f in (a.instructions, a.goals) if f)} and follow them." if a.instructions else f"Read {a.goals}."]
    if a.jobs:
        parts.append(f"Jobs running: {', '.join(running) or 'none'}. Ended, not looked at yet: {', '.join(ended) or 'none'}.")
    return " ".join(parts + trouble + ([summary(rows, now.date(), a.soon)] if rows else []))


def main(argv: list[str] | None = None, now: dt.datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("goals", type=lambda p: Path(p).expanduser().resolve())
    ap.add_argument("--to", metavar="COMMAND", help="gets the message as its input and wakes the agent")
    ap.add_argument("--instructions", type=lambda p: Path(p).expanduser().resolve(), help="what to do at a check-in, and what needs a yes")
    ap.add_argument("--soon", type=int, default=3, metavar="DAYS")
    ap.add_argument("--full-hours", type=lambda s: {int(h) for h in s.split(",")})
    ap.add_argument("--jobs", metavar="COMMAND")
    a = ap.parse_args(argv)
    now = now or dt.datetime.now()
    message = check(a, now)
    if message is None or not a.to:
        print(message or "nothing to do, nobody woken")
        return 0
    return 0 if wake(message, a.to) else 1


if __name__ == "__main__":
    sys.exit(main())
