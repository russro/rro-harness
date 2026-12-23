"""engine/ on a chat app in memory. The agents are stand-ins; in the tests that kill, the engine is a real process."""
import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agents.base import Agent, Answer, Capabilities
from chat.base import Button, ChatError, Message, Place, Ref, Unreachable
from chat.memory import MemoryChat
from engine import prompts
from engine.engine import HELP, STOP, Engine, Settings
from engine.store import InUse, Store

ROOT = Path(__file__).resolve().parent.parent
HERE, THERE = Place("room"), Place("other")
SUMMARY = "SUMMARY: the report is half done\n**Open:** page 2\n**Where:** report.md"


class Fake(Agent):
    """Does what the test says: answers = what comes back, one after the other; "wait" in a prompt waits for go or stop."""
    name = "fake"

    def __init__(self, answers=(), can=Capabilities(sessions=True, steer=True, models=True, context_size=True)):
        self.can, self.answers, self.asked, self.steers = can, list(answers), [], []
        self.go, self.stopped, self.busy = asyncio.Event(), False, False

    async def ask(self, prompt, resume=False):
        raise AssertionError("the engine names its sessions")

    async def work(self, prompt, session=None, model=None):
        self.asked.append((prompt, session, model))
        self.busy, self.group, self.stopped, read = True, 1, False, len(self.steers)
        try:
            if "wait" in prompt.split("# New messages")[-1]:
                self.go.clear()
                await self.go.wait()
        finally:
            self.busy, self.group = False, None
        if self.stopped:
            return Answer("", "stopped", session or "s1", 10)
        a = SUMMARY if prompt.startswith("This session ends") else self.answers.pop(0) if self.answers else f"answer {len(self.asked)}"
        a = a if isinstance(a, Answer) else Answer(a, tokens=10)
        a.session = a.session or session or f"s{len(self.asked)}"
        a.read = frozenset(k for k, _ in self.steers[read:])
        return a

    async def steer(self, key, text):
        if self.busy:
            self.steers.append((key, text))
        return self.busy

    async def stop(self):
        self.stopped = True
        self.go.set()


class Bed:
    """An engine that runs, with everything a test wants to look at."""

    def __init__(self, tmp_path, answers=(), can=None, chat=None, agents=None, **settings):
        self.chat = chat or MemoryChat({"room": {"ada"}, "other": {"ada"}})
        self.chat.max_len = 5000
        self.agents = agents if agents is not None else {}
        self.answers, self.can = answers, can
        self.store = Store(tmp_path / "e.db")
        more = {k: settings.pop(k) for k in ("router", "route", "hear") if k in settings}
        self.engine = Engine(self.chat, self.make, self.store, Settings(**{"status_every": 0.02, "first_wait": 0.05, "hold_first": 0.2, **settings}), **more)

    def make(self, lane):
        self.agents[lane] = Fake(self.answers, **({"can": self.can} if self.can else {}))
        return self.agents[lane]

    async def __aenter__(self):
        self.task = asyncio.create_task(self.engine.run())
        await asyncio.sleep(0.01)
        return self

    async def __aexit__(self, *_):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.store.close()

    def texts(self, place=HERE):
        return [t for r, (t, b) in self.chat.shown.items() if r.place.channel == place.channel and not t.startswith("Working")]

    def states(self):
        return [r["state"] for r in self.store.rows("SELECT state FROM inbox ORDER BY seq")]


async def until(check, what="it"):
    for _ in range(800):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"waited too long for {what}")


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


# --- queue, lanes, sessions ---
def test_answers_and_goes_on_in_the_same_session(tmp_path):
    async def go():
        async with Bed(tmp_path, instructions="You are Ed.") as b:
            await b.chat.write(HERE, "ada", "first")
            await until(lambda: b.texts() == ["answer 1"])
            await b.chat.write(HERE, "ada", "second")
            await until(lambda: len(b.texts()) == 2)
            (p1, s1, _), (p2, s2, _) = b.agents["room"].asked
            assert (s1, s2) == (None, "s1") and "You are Ed." in p1 and "You are Ed." not in p2 and "first" not in p2
            assert b.states() == ["done", "done"]
    run(go())


def test_one_long_job_does_not_hold_up_another_channel_and_sessions_stay_apart(tmp_path):
    async def go():
        async with Bed(tmp_path) as b:
            await b.chat.write(HERE, "ada", "wait")
            await until(lambda: b.agents.get("room") and b.agents["room"].busy)
            await b.chat.write(THERE, "ada", "quick")
            await until(lambda: b.texts(THERE) == ["answer 1"])
            assert b.agents["room"].busy and b.agents["other"] is not b.agents["room"]
            b.agents["room"].go.set()
            await until(lambda: b.texts(HERE))
            assert {r["lane"] for r in b.store.rows("SELECT * FROM sessions")} == {"room", "other"}
    run(go())


def test_no_more_jobs_at_once_than_allowed(tmp_path):
    async def go():
        async with Bed(tmp_path, max_jobs=1) as b:
            await b.chat.write(HERE, "ada", "wait")
            await until(lambda: b.agents.get("room") and b.agents["room"].busy)
            await b.chat.write(THERE, "ada", "quick")
            await asyncio.sleep(0.1)
            assert not b.agents["other"].asked
            b.agents["room"].go.set()
            await until(lambda: b.texts(THERE))
    run(go())


def test_the_same_event_twice_is_one_message(tmp_path):
    async def go():
        async with Bed(tmp_path) as b:
            m = Message(Ref(HERE, "9"), "ada", "ada", "once")
            for _ in range(3):
                await b.engine.on_event(m)
            await until(lambda: b.texts())
            await b.engine.on_event(m)
            await asyncio.sleep(0.05)
            assert len(b.agents["room"].asked) == 1
    run(go())


def test_an_agent_without_exact_sessions_starts_fresh_with_the_last_messages(tmp_path):
    async def go():
        async with Bed(tmp_path, can=Capabilities()) as b:
            await b.chat.write(HERE, "ada", "the code word is plum")
            await until(lambda: b.texts())
            await b.chat.write(HERE, "ada", "what was it?")
            await until(lambda: len(b.texts()) == 2)
            prompt, session, _ = b.agents["room"].asked[1]
            assert session is None and "plum" in prompt and "you: answer 1" in prompt
    run(go())


def test_threads_can_have_lanes_of_their_own_and_are_answered_where_they_are(tmp_path):
    async def go():
        async with Bed(tmp_path, lane_per_thread=True) as b:
            await b.chat.write(HERE, "ada", "wait")
            await b.chat.write(Place("room", "t1"), "ada", "in the thread")
            await until(lambda: "room/t1" in b.agents and Place("room", "t1") in [r.place for r in b.chat.shown])
            assert b.agents["room"].busy
    run(go())


# --- during a run ---
def test_a_message_during_the_run_reaches_the_agent_and_is_done_only_if_it_was_read(tmp_path):
    async def go():
        async with Bed(tmp_path) as b:
            await b.chat.write(HERE, "ada", "wait")
            await until(lambda: b.agents.get("room") and b.agents["room"].busy)
            a = b.agents["room"]
            await b.chat.write(HERE, "ada", "only page 1")
            await until(lambda: a.steers)
            assert "only page 1" in a.steers[0][1]
            a.go.set()
            await until(lambda: b.texts())
            assert b.states() == ["done", "done"] and len(a.asked) == 1
            # and now one that the agent never confirms
            await b.chat.write(HERE, "ada", "wait again")
            await until(lambda: a.busy)

            async def deaf(key, text):
                return True
            a.steer = deaf
            await b.chat.write(HERE, "ada", "did you see this?")
            await until(lambda: b.states()[-1] == "given")
            a.go.set()
            await until(lambda: len(a.asked) == 3)
            assert "did you see this?" in a.asked[2][0]
            await until(lambda: b.states()[-1] == "done")
            assert b.store.row("SELECT tries FROM inbox ORDER BY seq DESC LIMIT 1")["tries"] == 1
    run(go())


def test_without_steering_it_is_the_next_turn(tmp_path):
    async def go():
        async with Bed(tmp_path, can=Capabilities(sessions=True)) as b:
            await b.chat.write(HERE, "ada", "wait")
            await until(lambda: b.agents.get("room") and b.agents["room"].busy)
            await b.chat.write(HERE, "ada", "next")
            await asyncio.sleep(0.05)
            b.agents["room"].go.set()
            await until(lambda: len(b.texts()) == 2)
            assert not b.agents["room"].steers and "next" in b.agents["room"].asked[1][0]
    run(go())


@pytest.mark.parametrize("how", ["button", "word"])
def test_stop(tmp_path, how):
    async def go():
        async with Bed(tmp_path) as b:
            await b.chat.write(HERE, "ada", "wait")
            await until(lambda: b.agents.get("room") and b.agents["room"].busy)
            status = b.engine.lanes["room"].status
            assert b.chat.shown[status][1] == (STOP,)
            await (b.chat.click(status, "ada", "stop") if how == "button" else b.chat.write(HERE, "ada", "Stop"))
            await until(lambda: b.texts() == ["Stopped."])
            await until(lambda: status not in b.chat.shown)
            assert set(b.states()) == {"done"}
    run(go())


def test_a_stop_that_was_missed_drops_what_was_written_before_it_and_not_what_runs_now(tmp_path):
    async def go():
        async with Bed(tmp_path, max_jobs=1) as b:
            await b.chat.write(THERE, "ada", "wait")  # holds the only slot
            await until(lambda: b.agents.get("other") and b.agents["other"].busy)
            await b.engine.on_event(Message(Ref(HERE, "1"), "ada", "ada", "delete it all", sent=100, late=True))
            await b.engine.on_event(Message(Ref(HERE, "2"), "ada", "ada", "stop", sent=101, late=True))
            await b.engine.on_event(Message(Ref(HERE, "3"), "ada", "ada", "just look", sent=102, late=True))
            b.agents["other"].go.set()
            await until(lambda: b.texts())
            assert "delete it all" not in b.agents["room"].asked[0][0].split("# New messages")[1] and "just look" in b.agents["room"].asked[0][0]
    run(go())


def test_edits_and_deletions(tmp_path):
    async def go():
        async with Bed(tmp_path, max_jobs=1) as b:
            await b.chat.write(THERE, "ada", "wait")
            await until(lambda: b.agents.get("other") and b.agents["other"].busy)
            one, two = await b.chat.write(HERE, "ada", "teh first"), await b.chat.write(HERE, "ada", "never mind this")
            await b.chat.rewrite(one, "ada", "the first")
            await b.chat.take_back(two)
            await until(lambda: b.states()[1:] == ["queued", "deleted"])
            b.agents["other"].go.set()
            await until(lambda: b.texts())
            prompt = b.agents["room"].asked[0][0]
            assert "the first" in prompt and "teh" not in prompt and "never mind" not in prompt
            assert b.store.message("room", two.id)["text"] == ""
            # during a run the agent hears of it, once
            ref = await b.chat.write(HERE, "ada", "wait")
            await until(lambda: b.agents["room"].busy)
            for _ in range(2):
                await b.chat.rewrite(ref, "ada", "wait, in French")
            await until(lambda: b.agents["room"].steers)
            await b.chat.take_back(ref)
            await until(lambda: len(b.agents["room"].steers) == 2)
            assert "in French" in b.agents["room"].steers[0][1] and "deleted" in b.agents["room"].steers[1][1]
            b.agents["room"].go.set()
            await until(lambda: len(b.texts()) == 2)
            await b.chat.rewrite(one, "ada", "a typo less")  # long done: no new answer
            await asyncio.sleep(0.05)
            assert len(b.agents["room"].asked) == 2
    run(go())


# --- questions, files ---
def test_a_question_is_answered_once_also_after_a_restart(tmp_path):
    ask = 'Ready.\n```chat\n{"ask": "Deploy?", "options": ["Yes", "No"]}\n```'
    chat = MemoryChat({"room": {"ada"}})

    async def go():
        async with Bed(tmp_path, [ask], chat=chat) as b:
            await b.chat.write(HERE, "ada", "deploy")
            await until(lambda: "Deploy?" in b.texts())
            assert b.texts() == ["Ready.", "Deploy?"]
        async with Bed(tmp_path, chat=chat) as b:
            ref = next(r for r, (t, _) in chat.shown.items() if t == "Deploy?")
            assert chat.shown[ref][1] == (Button("Yes", "0"), Button("No", "1"))
            for value in ("0", "1", "0"):
                await chat.click(ref, "ada", value)
            await until(lambda: "answer 1" in b.texts())
            await asyncio.sleep(0.05)
            assert '[clicked "Yes" on: "Deploy?"]' in b.agents["room"].asked[0][0] and len(b.agents["room"].asked) == 1
            assert chat.shown[ref] == ("Deploy?\n→ **Yes** (ada)", ())
    run(go())


def test_files_go_out_only_from_the_allowed_folder(tmp_path):
    box = tmp_path / "box"
    box.mkdir()
    (box / "plot.png").write_bytes(b"x")
    (box / "notes.txt").write_text("the token is hush-hush-1")
    (tmp_path / "private.txt").write_text("x")
    (box / "link.txt").symlink_to(tmp_path / "private.txt")
    files = [str(box / "plot.png"), str(box / "notes.txt"), str(tmp_path / "private.txt"), str(box / "link.txt")]

    async def go():
        async with Bed(tmp_path, ["Here, hush-hush-1\n```chat\n" + json.dumps({"files": files}) + "\n```"], send_from=[box], secrets=["hush-hush-1"]) as b:
            await b.chat.write(HERE, "ada", "send them")
            await until(lambda: len(b.texts()) == 5)
            assert b.texts()[0] == "Here, (removed)" and b.texts()[1] == "[plot.png]"
            assert all("was not sent" in t for t in b.texts()[2:])
    run(go())


def test_a_block_that_cannot_be_read_stays_visible():
    assert prompts.read_answer("Hi\n```chat\n{not json}\n```").text.endswith("```")
    assert prompts.read_answer("Hi\n```chat\n[1]\n```").text.startswith("Hi\n```chat")
    assert prompts.read_answer('```chat\n{"ask": "What now?"}\n```').text == "What now?"


# --- failures and limits ---
def test_a_failure_is_tried_again_a_few_times_and_then_said(tmp_path):
    async def go():
        async with Bed(tmp_path, [Answer("boom", "failed")] * 3 + ["fine"], tries=3) as b:
            await b.chat.write(HERE, "ada", "do it")
            await until(lambda: b.states() == ["gave_up"])
            await until(lambda: len(b.texts()) == 2)
            assert "try again" in b.texts()[0] and "3 times" in b.texts()[1] and "boom" not in "".join(b.texts())
            assert "cut off or failed" in b.agents["room"].asked[1][0]
            await b.chat.write(HERE, "ada", "again please")
            await until(lambda: "fine" in b.texts())
    run(go())


def test_each_wait_is_longer_and_has_an_end(tmp_path):
    s = Store(tmp_path / "x.db")
    s.add(Message(Ref(HERE, "1"), "a", "a", "x"), "room")
    waits = []
    for _ in range(4):
        s.do("UPDATE inbox SET not_before=0")
        run_id, place = s.begin("room")
        s.take("room", run_id, place)
        s.failed(run_id, 9, 60, 200)
        waits.append(round(s.next_time("room") - time.time()))
    assert waits == [60, 120, 200, 200]


def test_a_usage_limit_holds_everybody_keeps_the_session_and_costs_no_try(tmp_path):
    async def go():
        async with Bed(tmp_path, ["one"], hold_first=1) as b:
            await b.chat.write(HERE, "ada", "first")
            await until(lambda: b.texts() == ["one"])
            b.agents["room"].answers = [Answer("", "limit"), Answer("", "limit"), "went on"]
            await b.chat.write(HERE, "ada", "second")
            await until(lambda: any("usage limit" in t for t in b.texts()))
            await until(lambda: b.store.row("SELECT times FROM holds")["times"] == 2)  # tried again, still limited
            await b.chat.write(THERE, "ada", "me too")
            await until(lambda: any("usage limit" in t for t in b.texts(THERE)))
            assert not b.agents["other"].asked
            await until(lambda: b.texts()[-1] == "went on" and len(b.texts(THERE)) == 2, "the end of the limit")
            assert [s for _, s, _ in b.agents["room"].asked] == [None, "s1", "s1", "s1"]
            assert sum("usage limit" in t for t in b.texts()) == 1  # one line for one outage
            assert {r["tries"] for r in b.store.rows("SELECT tries FROM inbox")} == {1}
            assert not b.store.rows("SELECT * FROM holds")
    run(go())


def test_a_new_session_that_a_limit_ended_before_it_began_gets_its_instructions_again(tmp_path):
    async def go():
        async with Bed(tmp_path, [Answer("", "limit", "dead"), "ok"], instructions="You are Ed.") as b:
            await b.chat.write(HERE, "ada", "hi")
            await until(lambda: "ok" in b.texts())
            assert b.agents["room"].asked[1][1] is None and "You are Ed." in b.agents["room"].asked[1][0]
    run(go())


def test_an_answer_waits_while_the_chat_app_is_gone_and_the_work_is_not_done_twice(tmp_path):
    class Shaky(MemoryChat):
        error = None

        async def _send(self, place, text, buttons, reply_to):
            if self.error and not text.startswith("Working"):
                raise self.error
            return await super()._send(place, text, buttons, reply_to)
    chat = Shaky({"room": {"ada"}})

    async def go():
        chat.error = Unreachable("no network")
        async with Bed(tmp_path, chat=chat) as b:
            await chat.write(HERE, "ada", "hi")
            await until(lambda: b.states() == ["done"])
            assert not b.texts()
        chat.error = None
        async with Bed(tmp_path, chat=chat) as b:
            b.store.do("UPDATE outbox SET not_before=0")
            b.engine.lane("room").poke()
            await until(lambda: b.texts() == ["answer 1"])
            assert not b.agents["room"].asked
            chat.error = ChatError("too_odd")  # refused, not gone: no endless trying
            await chat.write(HERE, "ada", "again")
            await until(lambda: [r["state"] for r in b.store.rows("SELECT state FROM outbox ORDER BY id")][-2:] == ["failed", "failed"])
    run(go())


# --- sessions end ---
@pytest.mark.parametrize("why", ["quiet", "big", "asked", "rules", "runs"])
def test_a_session_ends_with_a_handover_that_the_next_one_gets(tmp_path, why):
    rules = {"now": "You are Ed."}
    settings = {"quiet": {"quiet_after": 0.3}, "runs": {"max_runs": 1, "can": Capabilities(sessions=True)}}.get(why, {})

    async def go():
        async with Bed(tmp_path, [Answer("one", tokens=700, window=1000)] if why == "big" else ["one"], instructions=lambda lane: rules["now"], **settings) as b:
            await b.chat.write(HERE, "ada", "write the report")
            await until(lambda: "one" in b.texts())
            a = b.agents["room"]
            if why == "asked":
                await b.chat.write(HERE, "ada", "!new")
            if why == "rules":
                rules["now"] = "You are Eve."
                await b.chat.write(HERE, "ada", "go on")
            await until(lambda: len(a.asked) >= 2)
            assert a.asked[1][0].startswith("This session ends here") and a.asked[1][1] == "s1"
            if why != "rules":
                await until(lambda: b.store.last_end("room"))
                await b.chat.write(HERE, "ada", "go on")
            await until(lambda: len(a.asked) >= 3)
            prompt, session, _ = a.asked[2]
            assert session is None and rules["now"] in prompt and "the report is half done" in prompt and "ada (id 1): write the report" in prompt
            assert b.store.last_end("room")["why"] == ("big" if why == "runs" else why)
            assert not any("SUMMARY" in t for t in b.texts())
    run(go())


def test_a_handover_has_parts_and_anything_else_is_none():
    h = prompts.Handover.read(SUMMARY)
    assert h.summary == "the report is half done" and h.parts == {"Open": "page 2", "Where": "report.md"}
    assert prompts.Handover.read("Sure, I'll write one.") is None


# --- the router only watches ---
@pytest.mark.parametrize("route, used", [(False, None), (True, "small")])
def test_the_router_only_takes_notes_unless_it_is_switched_on(tmp_path, route, used):
    async def go():
        async with Bed(tmp_path, router=lambda texts, lane: "small", route=route) as b:
            await b.chat.write(HERE, "ada", "hi")
            await until(lambda: b.texts())
            r = b.store.row("SELECT * FROM runs")
            assert (b.agents["room"].asked[0][2], r["suggested"], r["model"]) == (used, "small", used)
    run(go())


# --- crashes ---
def test_only_one_engine_for_a_file(tmp_path):
    a, b = Store(tmp_path / "x.db"), Store(tmp_path / "x.db")
    a.lock()
    with pytest.raises(InUse):
        b.lock()
    assert os.stat(tmp_path / "x.db").st_mode & 0o077 == 0


def test_an_end_in_good_order_costs_no_try(tmp_path):
    chat = MemoryChat({"room": {"ada"}})

    async def go():
        async with Bed(tmp_path, chat=chat) as b:
            await chat.write(HERE, "ada", "wait")
            await until(lambda: b.agents.get("room") and b.agents["room"].busy)
        s = Store(tmp_path / "e.db")
        r = s.row("SELECT * FROM inbox")
        assert (r["state"], r["tries"], r["cut"]) == ("queued", 0, 1) and not any(t.startswith("Working") for t, _ in chat.shown.values())
        s.close()
    run(go())


CHILD = '''
import asyncio, os, sys
sys.path.insert(0, {root!r})
from pathlib import Path
from agents.stream import ClaudeAgent
from chat.base import Message, Place, Ref
from chat.memory import MemoryChat
from engine.engine import Engine, Settings
from engine.store import Store
here, die = Path({here!r}), {die!r}

class Chat(MemoryChat):
    async def _send(self, place, text, buttons, reply_to):
        if die == "before sending" and text.startswith("did:"): os._exit(9)
        with open(here / "said", "a") as f: f.write(text.splitlines()[-1] + "\\n")
        ref = await super()._send(place, text, buttons, reply_to)
        if die == "after sending" and text.startswith("did:"): os._exit(9)
        return ref

store = Store(here / "e.db")
if die == "in the transaction":
    store.end_run = lambda *a, **k: os._exit(9)
if die == "after settling":
    import engine.engine as E
    old = E.Lane._settle
    def settle(self, *a): old(self, *a); os._exit(9)
    E.Lane._settle = settle
chat = Chat({{"room": {{"ada"}}}})
chat.max_len = 5000
engine = Engine(chat, lambda lane: ClaudeAgent(str(here), command=[sys.executable, {agent!r}]), store, Settings(first_wait=0.1))

async def main():
    task = asyncio.create_task(engine.run())
    await asyncio.sleep(0.05)
    if len(sys.argv) > 1:
        await chat._inbox.put(Message(Ref(Place("room"), "m1"), "ada", "ada", sys.argv[1]))
    await task
asyncio.run(main())
'''


def start(tmp_path, die="", *words):
    script = tmp_path / f"engine_{die.replace(' ', '_') or 'ok'}.py"
    script.write_text(CHILD.format(root=str(ROOT), here=str(tmp_path), die=die, agent=str(ROOT / "tests/stand_in_agent.py")))
    return subprocess.Popen([sys.executable, str(script), *words], stderr=subprocess.DEVNULL)


def wait_for(check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("waited too long")


def look(tmp_path, sql):
    s = Store(tmp_path / "e.db")
    try:
        return [tuple(r) for r in s.rows(sql)]
    finally:
        s.close()


@pytest.mark.parametrize("die, answers", [("in the transaction", 1), ("after settling", 1), ("before sending", 1), ("after sending", 2)])
def test_killed_at_any_step_it_is_late_and_not_lost(tmp_path, die, answers):
    first = start(tmp_path, die, "say hello")
    assert first.wait(20) == 9
    second = start(tmp_path)
    try:
        wait_for(lambda: look(tmp_path, "SELECT count(*) FROM outbox WHERE state='queued'") == [(0,)]
                 and look(tmp_path, "SELECT state FROM inbox") == [("done",)])
    finally:
        second.send_signal(signal.SIGINT)
        second.wait(20)
    said = (tmp_path / "said").read_text().splitlines()
    assert sum(t.startswith("did:") for t in said) == answers  # sent, but the crash came before that was written down: the one case of twice


def test_after_a_kill_the_old_agent_is_ended_and_the_job_is_done_again(tmp_path):
    first = start(tmp_path, "", "CHILD HANG")
    wait_for(lambda: (tmp_path / "child.pid").exists() and (tmp_path / "child.pid").read_text().strip())
    child = int((tmp_path / "child.pid").read_text())
    pid = look(tmp_path, "SELECT pid FROM runs")[0][0]
    first.send_signal(signal.SIGKILL)
    first.wait()
    os.kill(pid, 0)  # it outlived the engine
    (tmp_path / "child.pid").unlink()
    second = start(tmp_path)
    try:
        wait_for(lambda: len(look(tmp_path, "SELECT id FROM runs")) == 2)
        assert not subprocess.run(["ps", "-o", "pid=", "-p", f"{pid},{child}"], capture_output=True, text=True).stdout.strip()
        assert "going on now" in (tmp_path / "said").read_text()
        assert look(tmp_path, "SELECT cut, tries FROM inbox") == [(1, 2)]
    finally:
        second.send_signal(signal.SIGINT)
        second.wait(20)
    left = look(tmp_path, "SELECT state, tries FROM inbox")
    assert left == [("queued", 1)]  # ended in good order this time


# --- the program ---
def test_the_program_says_what_is_missing_and_whether_it_lives(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SLACK_", "DISCORD_"))}
    (tmp_path / "config.yaml").write_text(json.dumps({"engine": {"chat": "slack", "db": str(tmp_path / "e.db"), "channels": {}, "agent": "claude"}}))
    env.update(RROH_CONFIG=str(tmp_path / "config.yaml"), RROH_ENV_FILE=str(tmp_path / "none"))

    def call(*args):
        return subprocess.run([sys.executable, "-m", "engine", *args], cwd=ROOT, env=env, capture_output=True, text=True)
    r = call("--check")
    assert r.returncode == 2 and "SLACK_BOT_TOKEN is missing" in r.stderr and "names nobody" in r.stderr
    assert call("--status").returncode == 1
    s = Store(tmp_path / "e.db")
    s.beat()
    s.add(Message(Ref(HERE, "1"), "a", "a", "x"), "room")
    s.close()
    r = call("--status")
    assert r.returncode == 0 and "waiting: 1 in room" in r.stdout


def test_help_needs_no_agent(tmp_path):
    async def go():
        async with Bed(tmp_path) as b:
            await b.chat.write(HERE, "ada", "!help")
            await until(lambda: b.texts() == [HELP])
            assert not b.agents["room"].asked
    run(go())


def test_a_run_from_before_the_limit_does_not_end_the_hold(tmp_path):
    s = Store(tmp_path / "x.db")
    s.add(Message(Ref(HERE, "1"), "a", "a", "x"), "room")
    before, _ = s.begin("room")
    s.set_hold("p", "limit", None, 60, 60)
    s.release("p", before)
    assert s.hold("p")
    s.release("p", s.begin("room")[0])
    assert not s.hold("p")


def test_stop_while_the_agent_is_only_starting(tmp_path):
    class Slow(Fake):
        async def work(self, prompt, session=None, model=None):
            self.asked.append((prompt, session, model))
            await self.go.wait()                      # the process is being made
            self.go.clear()
            self._began(os.getpid())
            await self.go.wait()                      # and now it works
            return Answer("", "stopped", "s1")

        async def stop(self):
            if self.group:
                self.go.set()

    async def go():
        async with Bed(tmp_path) as b:
            slow = Slow()
            b.engine.make_agent = lambda lane: slow
            await b.chat.write(HERE, "ada", "hi")
            await until(lambda: slow.asked)
            await b.chat.write(HERE, "ada", "stop")
            await asyncio.sleep(0.05)
            slow.go.set()
            await until(lambda: b.texts() == ["Stopped."])
    run(go())
