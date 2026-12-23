"""Start an agent's command so that it can be ended for sure, with everything it has started.

A process group is not enough: Claude Code gives every shell command a session of its own, so a background job whose shell has ended is
neither in the agent's group nor below it. `Tree` finds those too:

    tree = Tree()
    p = subprocess.Popen(command, env=tree.env(), start_new_session=True)
    tree.began(p.pid)
    ...
    tree.end()       to stop it: everything the run has started ends. From asyncio: await asyncio.to_thread(tree.end)
    tree.close()     it ended by itself: its background jobs may go on

What lives on after end(), on purpose: a session that was cut loose from the agent (tmux, a daemon, `setsid -f`), with all that is in it.
Linux: found by a mark in the environment, in /proc. A program that starts others with an empty environment hides them.
macOS: there is no /proc, and `ps` doesn't show the environment of Apple's own programs, so a thread also looks
which sessions the run has: whenever the agent starts something, and every WATCH seconds. Limit there: what a shell left behind that was gone
within a few hundredths of a second can be missed, if it is one of those programs.
Not Windows.
"""
from __future__ import annotations

import asyncio
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
import uuid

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
    """Ask one process group to end, then make it. True if nothing of it is left. For an agent use Tree, which reaches more.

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


class Tree:
    """One run of an agent, and everything it starts."""
    MARK = "RRO_RUN"
    WATCH = 0.25                                   # seconds between two looks
    PROC = sys.platform.startswith("linux")        # False: with `ps` and by watching

    def __init__(self):
        self.mark, self.pid = uuid.uuid4().hex, 0
        self.sessions: set[int] = set()            # that the run has, or had while something of it still runs
        self.loose: set[int] | None = None         # leaders of the sessions that were cut loose; decided when the end begins
        self._over, self._lock = threading.Event(), threading.Lock()

    def env(self, base=None) -> dict[str, str]:
        """The environment to start the agent with. base: None for the one of this process."""
        return {**(os.environ if base is None else base), self.MARK: self.mark}

    def began(self, pid: int) -> None:
        """pid has to lead a session of its own (start_new_session=True)."""
        self.pid, self.sessions = pid, {pid}
        if not self.PROC:
            threading.Thread(target=self._watch, daemon=True).start()

    @classmethod
    def left_over(cls, pid: int) -> "Tree":
        """The run of an agent that is still there although the bot that started it is gone. Check same_process() first."""
        tree = cls()
        tree.mark = cls._marks([pid]).get(pid, "") or tree.mark
        tree.pid, tree.sessions = pid, {pid}
        return tree

    def close(self) -> None:
        self._over.set()

    def end(self, grace: float = 3, last: float = 5) -> bool:
        """Ask everything to end, and after `grace` seconds make it. True if nothing is left. Blocks. May be called twice."""
        with self._lock:
            self._over.set()
            asked, start = set(), time.monotonic()
            while (now := time.monotonic() - start) < grace + last:
                left = self.members()
                if not left:
                    return True
                for pid in left if now >= grace else left - asked:
                    try:
                        os.kill(pid, signal.SIGKILL if now >= grace else signal.SIGTERM)
                    except (ProcessLookupError, PermissionError):
                        pass
                asked |= left
                time.sleep(0.05)
            return not self.members()

    def members(self) -> set[int]:
        """What belongs to the run now, without what was cut loose."""
        table, marks = self._look()
        mine = self._mine(table, marks)
        if self.loose is None and self._over.is_set():
            # Only now, before anything ends: later a shell of the agent has lost its parent too
            self.loose = {p for p in mine if p != self.pid and table[p][1] == p and table[p][0] not in mine}
        if self.loose:
            mine -= self._spread(table, {p for p in table if p in self.loose or table[p][1] in self.loose})
        return mine

    # --- how it looks ---
    def _mine(self, table, marks) -> set[int]:
        return self._spread(table, {p for p, (_, session) in table.items() if session in self.sessions or marks.get(p) == self.mark}) - {os.getpid()}

    @staticmethod
    def _spread(table, found: set[int]) -> set[int]:
        """These, what they have started, and who shares a session with one of those that lead theirs."""
        while True:
            more = {p for p, (parent, session) in table.items() if p not in found and (parent in found or session in found)}
            if not more:
                return found
            found = found | more

    def _watch(self) -> None:
        after = [0.02, 0.05, 0.1]  # a new shell gets its own session a moment after its start, so look again
        forks = self._forks()
        waits = []
        while not self._over.is_set():
            if waits:
                self._over.wait(waits.pop(0))
            elif forks:
                try:
                    if forks.control(None, 1, self.WATCH):
                        waits = list(after)
                except OSError:
                    forks = None
            else:
                self._over.wait(self.WATCH)
            if self._over.is_set():
                break
            try:
                table, marks = self._look()
            except (OSError, subprocess.SubprocessError):
                continue
            # Sessions in which nothing runs any more are forgotten: their number can be used again
            seen = {table[p][1] for p in self._mine(table, marks)}
            if not self._over.is_set():
                self.sessions = seen | {self.pid}

    def _forks(self):
        """On macOS: tells at once when the agent starts a process. None where that isn't possible."""
        if not hasattr(select, "kqueue"):
            return None
        try:
            q = select.kqueue()
            q.control([select.kevent(self.pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD | select.KQ_EV_CLEAR, select.KQ_NOTE_FORK)], 0)
            return q
        except OSError:
            return None

    def _look(self) -> tuple[dict[int, tuple[int, int]], dict[int, str]]:
        """pid -> (parent, session) of what runs, without what has ended; and pid -> mark."""
        table = {}
        if self.PROC:
            for name in os.listdir("/proc"):
                if name.isdigit():
                    try:
                        with open(f"/proc/{name}/stat", errors="replace") as f:
                            state, parent, _, session = f.read().rpartition(")")[2].split()[:4]
                    except (OSError, ValueError):
                        continue
                    if state not in "ZX":
                        table[int(name)] = (int(parent), int(session))
            return table, self._marks(table)
        ps = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,stat="], capture_output=True, text=True, timeout=10)
        for line in ps.stdout.splitlines():
            pid, parent, state = line.split()[:3]
            if state[0] != "Z":
                try:
                    table[int(pid)] = (int(parent), os.getsid(int(pid)))
                except OSError:  # it has just ended, or is none of ours
                    pass
        return table, self._marks(table)

    @classmethod
    def _marks(cls, pids) -> dict[int, str]:
        found = {}
        if cls.PROC:
            key = cls.MARK.encode() + b"="
            for pid in pids:
                try:
                    with open(f"/proc/{pid}/environ", "rb") as f:
                        for entry in f.read().split(b"\0"):
                            if entry.startswith(key):
                                found[pid] = entry[len(key):].decode(errors="replace")
                except OSError:  # it has ended, or belongs to somebody else
                    pass
        elif sys.platform == "darwin":
            ps = subprocess.run(["ps", "-A", "-E", "-ww", "-o", "pid=,command="], capture_output=True, text=True, errors="replace", timeout=10)
            pids = set(pids)
            for line in ps.stdout.splitlines():
                pid, _, rest = line.strip().partition(" ")
                if (m := re.search(rf"(?:^|\s){cls.MARK}=([0-9a-f]{{32}})(?:\s|$)", rest)) and pid.isdigit() and int(pid) in pids:
                    found[int(pid)] = m[1]
        return found
