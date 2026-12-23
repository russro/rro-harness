"""agents/process.py, Tree: a stop ends everything the run has started, and nothing else. Real processes, on Linux and macOS."""
import asyncio
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from agents.base import CommandAgent
from agents.process import Tree
from test_manager_loop import FakeBridge, make_loop, msg

LINUX = sys.platform.startswith("linux")
STUBBORN = "import os,signal,sys,time; signal.signal(15, signal.SIG_IGN); open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(60)"
LOOSE = "import subprocess,sys; subprocess.Popen([sys.executable, '-c', *sys.argv[1:]], start_new_session=True)"

# Like Claude Code: every shell command in a session of its own. `lives`: how long the shell of the background jobs is there
AGENT = r'''
import os, signal, subprocess, sys, time
d, child, loose, lives, how = sys.argv[1:6]
py = sys.executable
sh = lambda line: subprocess.Popen(["sh", "-c", line, "sh", py, child, d, loose, lives], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
sh('"$1" -c "$2" "$3/orphan" & sleep 60 & echo $! > "$3/system"; sleep "$5"; exit 0').wait()
sh('"$1" -c "$4" "$2" "$3/loose"').wait()
sh('"$1" -c "$2" "$3/child"; true')
subprocess.Popen([py, "-c", child, d + "/tool"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if how == "quit": signal.signal(15, lambda *_: os._exit(0))
if how == "deaf": signal.signal(15, signal.SIG_IGN)
while not all(os.path.exists(f"{d}/{n}") and open(f"{d}/{n}").read().strip() for n in ("orphan", "system", "loose", "child", "tool")): time.sleep(0.02)
open(d + "/ready", "w").write("1")
if how == "ends": sys.exit(0)
time.sleep(60)
'''
ENDED = ("orphan", "system", "child", "tool")


def alive(pid):
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(r) and not r.startswith("Z")


def wait(check, seconds=20):
    until = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < until, "waited too long"
        time.sleep(0.02)


class Run:
    def __init__(self, d, how="plain", lives=0.8):
        d.mkdir()
        self.d, self.tree = d, Tree()
        self.p = subprocess.Popen(self.argv(d, how, lives), env=self.tree.env(), start_new_session=True)
        self.tree.began(self.p.pid)
        wait((d / "ready").exists)

    @staticmethod
    def argv(d, how="plain", lives=0.8):
        return [sys.executable, "-c", AGENT, str(d), STUBBORN, LOOSE, str(lives), how]

    def alive(self, *names):
        return [n for n in names if alive(int((self.d / n).read_text()))]


@pytest.fixture
def runs(tmp_path):
    yield lambda name, *a: Run(tmp_path / name, *a)
    for f in tmp_path.glob("*/*"):
        if f.name in (*ENDED, "loose") and f.read_text().strip() and alive(int(f.read_text())):
            os.kill(int(f.read_text()), signal.SIGKILL)


@pytest.fixture(params=["proc", "ps"] if LINUX else ["ps"])
def way(request, monkeypatch):
    """On Linux also the way of macOS, there without the marks: only by watching."""
    monkeypatch.setattr(Tree, "PROC", request.param == "proc")


@pytest.mark.parametrize("how", ["plain", "quit", "deaf"])
def test_a_stop_ends_what_the_run_started_and_nothing_else(runs, way, how):
    a, b = runs("a", how), runs("b", how)
    sibling = subprocess.Popen(["sleep", "60"])
    try:
        assert a.alive(*ENDED, "loose") == [*ENDED, "loose"]
        assert a.tree.end(grace=0.5)
        a.p.wait(timeout=5)
        assert a.alive(*ENDED) == [] and a.alive("loose")
        assert b.p.poll() is None and b.alive(*ENDED, "loose") == [*ENDED, "loose"] and sibling.poll() is None
        assert a.tree.end(grace=0.5)  # once more does no harm
        assert a.alive("loose")
    finally:
        sibling.kill(); sibling.wait()
        b.tree.end(grace=0); b.p.wait(timeout=5)


def test_a_shell_that_was_gone_at_once(runs):
    """Too quick to be seen by watching: here the mark finds what it left. On macOS not Apple's own programs, so `system` isn't asked for."""
    a = runs("a", "plain", 0)
    assert a.tree.end(grace=0.5)
    a.p.wait(timeout=5)
    assert a.alive("orphan", "child", "tool") == []


@pytest.mark.skipif(sys.platform != "darwin", reason="there the watching wakes up when the agent starts something")
@pytest.mark.parametrize("n", range(5))
def test_a_short_shell_and_a_program_of_apple(runs, n):
    a = runs("a", "plain", 0.1)
    assert a.tree.end(grace=0.5)
    a.p.wait(timeout=5)
    assert a.alive(*ENDED) == []


def test_a_run_that_ends_by_itself_leaves_its_background_jobs(runs, way):
    a = runs("a", "ends")
    assert a.p.wait(timeout=10) == 0
    a.tree.close()
    time.sleep(0.5)
    assert a.alive("orphan", "system", "loose") == ["orphan", "system", "loose"]


def test_what_a_dead_bot_left_behind(runs):
    a = runs("a")
    a.tree.close()
    assert Tree.left_over(a.p.pid).end(grace=0.5)
    a.p.wait(timeout=5)
    assert a.alive(*(ENDED if LINUX else ("child", "tool", "orphan"))) == [] and a.alive("loose")


def test_stop_of_an_agent(runs, tmp_path):
    d = tmp_path / "c"; d.mkdir()
    code = tmp_path / "agent.py"; code.write_text(AGENT)

    async def go():
        (tmp_path / "args.json").write_text(json.dumps(Run.argv(d)))
        start = f"import json,os; a=json.load(open('{tmp_path}/args.json')); os.execv(a[0], a)"
        agent = CommandAgent("py", {"first": f"{sys.executable} -c {{prompt}}", "continue": "false"}, "m", str(tmp_path))
        job = asyncio.create_task(agent.ask(start))
        while not (d / "ready").exists():
            await asyncio.sleep(0.02)
        await agent.stop()
        assert (await job).problem == "stopped"
    asyncio.run(asyncio.wait_for(go(), 30))
    assert not [n for n in ENDED if alive(int((d / n).read_text()))]


def test_stop_in_the_telegram_loop(runs, tmp_path, monkeypatch):
    d = tmp_path / "c"; d.mkdir()
    (tmp_path / "args.json").write_text(json.dumps(Run.argv(d)))
    start = tmp_path / "start.py"
    start.write_text(f"import json,os; a=json.load(open({str(tmp_path / 'args.json')!r})); os.execv(a[0], a)")

    class Bridge(FakeBridge):
        def pending(self, *a, **k):
            return [msg(9, 111, "/stop")] if (d / "ready").exists() else []
    loop = make_loop(tmp_path, monkeypatch, Bridge([]), cmd=f"{sys.executable} {start}")
    assert loop.run_agent("first", "p")[0] == 130
    assert not [n for n in ENDED if alive(int((d / n).read_text()))]
    assert alive(int((d / "loose").read_text()))
