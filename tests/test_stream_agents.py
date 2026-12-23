"""agents/stream.py and agents/process.py, with a stand-in for the commands."""
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agents.base import CommandAgent
from agents.process import clean_env, end_group, group_alive, same_process, started
from agents.stream import ClaudeAgent, CodexAgent

STAND_IN = [sys.executable, str(Path(__file__).with_name("stand_in_agent.py"))]


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


def claude(tmp_path, **more):
    return ClaudeAgent(str(tmp_path), command=STAND_IN, **more)


async def until(check):
    while not check():
        await asyncio.sleep(0.01)


def alive(pid):
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(r) and not r.startswith("Z")


def test_a_session_is_named_and_continued_exactly(tmp_path):
    a = run(claude(tmp_path).work("hello"))
    assert (a.text, a.problem, a.tokens, a.window) == ("did: hello", None, 105, 1000) and a.session.startswith("new-")
    assert run(claude(tmp_path).work("more", "abc")).session == "abc"


@pytest.mark.parametrize("prompt, problem", [("LIMIT", "limit"), ("LOGIN", "login"), ("FAIL", "failed"), ("we talk about the usage limit and /login", None)])
def test_problems_are_known_by_events_not_by_words(tmp_path, prompt, problem):
    a = run(claude(tmp_path).work(prompt))
    assert a.problem == problem
    assert a.resets_at == (4000000000 if problem == "limit" else None)
    if problem == "failed":
        assert "something broke" in a.text


def test_a_message_during_the_run_is_read_and_confirmed(tmp_path):
    async def go():
        agent = claude(tmp_path)
        job = asyncio.create_task(agent.work("SLOW one"))
        await until(lambda: agent.step == "Bash: Look around")
        assert await agent.steer("k1", "only the first table")
        a = await job
        assert a.read == {"k1"} and a.text == "did: SLOW one\n\ndid: only the first table"
        assert not await agent.steer("k2", "too late")
    run(go())


@pytest.mark.parametrize("how", ["stop", "timeout", "cancel"])
def test_the_whole_group_ends_also_a_child_that_ignores_sigterm(tmp_path, how):
    async def go():
        agent = claude(tmp_path, timeout=1 if how == "timeout" else None)
        job = asyncio.create_task(agent.work("CHILD HANG"))
        await until(lambda: agent.step)
        child, group = int((tmp_path / "child.pid").read_text()), agent.group
        assert alive(child)
        if how == "stop":
            await agent.stop()
        if how == "cancel":
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
        else:
            assert (await job).problem == {"stop": "stopped", "timeout": "timeout"}[how]
        assert not alive(child) and not group_alive(group)
    run(go())


def test_a_child_that_holds_the_output_open_does_not_hold_up_the_answer(tmp_path):
    async def go():
        agent, groups, began = claude(tmp_path), [], time.monotonic()
        agent.on_start = groups.append
        assert (await agent.work("CHILD")).problem is None
        assert time.monotonic() - began < 8
        await end_group(groups[0], 0.1)
    run(go())


def test_codex_events_and_its_command_line(tmp_path):
    agent = CodexAgent(str(tmp_path), "m1", command=STAND_IN)
    a = run(agent.work("hi", "T9"))
    assert (a.text, a.problem, a.session) == ("rate limit is a topic: hi", None, "T9")
    assert run(agent.work("LIMIT")).problem == "limit"
    assert run(agent.work("LOGIN")).problem == "login"
    argv = agent.argv("T9", "m1")
    assert argv[-3:] == ["resume", "T9", "-"] and argv.index("--sandbox") < argv.index("resume") and "read-only" in argv


def test_any_command_can_have_exact_sessions(tmp_path):
    code = "import sys; print('session: S7', sys.argv[1:])"
    backend = {"first": f"{sys.executable} -c {{prompt}}", "continue": "false", "resume": f"{sys.executable} -c {{prompt}} go-on {{session}}",
               "session_pattern": r"session: (\w+)"}
    agent = CommandAgent("py", backend, "m", str(tmp_path))
    assert agent.can.sessions and not agent.can.steer
    assert run(agent.work(code)).session == "S7"
    assert "['go-on', 'S7']" in run(agent.work(code, "S7")).text
    plain = CommandAgent("py", {"first": f"{sys.executable} -c {{prompt}}", "continue": "false"}, "m", str(tmp_path))
    assert not plain.can.sessions and run(plain.work(code, "S7")).session is None  # never "the latest one"


def test_strict_unless_somebody_says_otherwise(tmp_path):
    argv = claude(tmp_path).argv(None, "")
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk" and not any("skip-permissions" in a for a in argv)
    assert "--permission-mode" not in claude(tmp_path, permissions=["--x"]).argv(None, "")


def test_the_agent_does_not_get_the_tokens_of_the_bot():
    source = {"PATH": "/bin", "SLACK_BOT_TOKEN": "secret", "MY_KEY": "k", "OTHER": "o"}
    assert clean_env(["MY_KEY"], source) == {"PATH": "/bin", "MY_KEY": "k"}


def test_a_pid_that_is_used_again_is_not_the_same_process():
    began = started(os.getpid())
    assert same_process(os.getpid(), began)
    assert not same_process(os.getpid(), "Thu Jan  1 00:00:00 2015") and not same_process(os.getpid(), "") and started(2 ** 22 + 1) == ""
