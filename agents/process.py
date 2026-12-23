"""Start an agent's command so that it can be ended for sure, with everything it has started.

Linux and macOS: it uses process groups and `ps`, not /proc or systemd. Not Windows.
Limit: a program that makes a session of its own (setsid, a daemon, tmux) has left the group and lives on.
"""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import time

# What a command line tool needs to run. Everything else, above all tokens, has to be named (keep=)
BASICS = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TMPDIR", "TZ", "LANG", "LC_ALL", "LC_CTYPE", "SSL_CERT_FILE", "SSL_CERT_DIR",
          "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR")


def clean_env(keep=(), source=None) -> dict[str, str]:
    """An environment for the agent without the bot's secrets. keep: more names it may have, such as its provider's API key."""
    source = os.environ if source is None else source
    return {k: source[k] for k in (*BASICS, *keep) if k in source}


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):  # macOS says "not permitted" when only ended processes are left
        return False


async def end_group(pgid: int, grace: float = 3, last: float = 5) -> bool:
    """Ask the whole group to end, then make it. True if nothing of it is left.

    It waits for the group, not for its first process: a child that ignores SIGTERM can outlive an agent that obeys it.
    """
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, last)):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            return True
        until = time.monotonic() + wait
        while time.monotonic() < until:
            if not group_alive(pgid):
                return True
            await asyncio.sleep(0.05)
    return not group_alive(pgid)


def started(pid: int) -> str:
    """When this process began, as text; "" if there is none. With the PID it says which process is meant: PIDs are used again."""
    r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    return " ".join(r.stdout.split())


def same_process(pid: int, began: str) -> bool:
    """Whether pid is still the process that began then. ps may be off by a second."""
    now = started(pid)
    if not began or not now:
        return False
    try:
        a, b = (time.mktime(time.strptime(t, "%a %b %d %H:%M:%S %Y")) for t in (began, now))
    except ValueError:
        return began == now
    return abs(a - b) <= 2
