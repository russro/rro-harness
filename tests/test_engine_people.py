"""engine/: what people see and ask for. Cancel, voice, private answers, threads, to-dos, and routines."""
import asyncio
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from agents.base import Answer, Capabilities
from chat.base import ChatError, Message, Place, Ref
from chat.memory import MemoryChat
from engine import prompts, routines
from engine import store as store_module
from engine.engine import CANCEL
from engine.routines import Routines, Wrong, health, read
from engine.store import Store
from test_engine import HERE, ROOT, THERE, Bed, Fake, run, until

DM = Place("dm-ada")
NO_STEER = Capabilities(sessions=True)


def block(text="", **d):
    return f"{text}\n```chat\n{json.dumps(d)}\n```"


def cancels(b):
    return [r for r, (_, buttons) in b.chat.shown.items() if CANCEL in buttons]


async def busy(b, text="wait", place=HERE):
    await b.chat.write(place, "ada", text)
    await until(lambda: b.agents.get(place.channel) and b.agents[place.channel].busy)
    return b.agents[place.channel]


# --- Cancel ---
def test_cancel_takes_back_exactly_its_own_message(tmp_path):
    async def go():
        async with Bed(tmp_path, can=NO_STEER, queued_after=0.05) as b:
            agent = await busy(b)
            await b.chat.write(HERE, "ada", "second")
            await b.chat.write(HERE, "ada", "third")
            await until(lambda: len(cancels(b)) == 2)
            notice = {json.loads(r["notice"])[2]: r["text"] for r in b.store.rows("SELECT * FROM inbox WHERE notice IS NOT NULL")}
            ref = next(r for r in cancels(b) if notice[r.id] == "second")
            await b.chat.click(ref, "ada", "cancel")
            await until(lambda: b.states() == ["given", "cancelled", "queued"])
            assert agent.busy and not agent.stopped  # what runs goes on
            await until(lambda: "Cancelled" in b.chat.shown[ref][0] and not b.chat.shown[ref][1])
            agent.go.set()
            await until(lambda: b.states() == ["done", "cancelled", "done"])
            assert "third" in agent.asked[1][0] and "second" not in agent.asked[1][0]
            await until(lambda: not cancels(b))  # no button is left when its message has had its turn
    run(go())


def test_cancel_also_while_all_places_are_taken_and_too_late_is_said(tmp_path):
    async def go():
        async with Bed(tmp_path, max_jobs=1, queued_after=0.05) as b:
            other = await busy(b, place=THERE)
            await b.chat.write(HERE, "ada", "wait here")
            await until(lambda: cancels(b))
            ref = cancels(b)[0]
            assert ref.place == HERE
            row = b.store.row("SELECT * FROM inbox WHERE text='wait here'")
            b.store.do("UPDATE inbox SET state='given' WHERE seq=?", row["seq"])  # it begins in the very moment of the click
            await b.chat.click(ref, "ada", "cancel")
            await until(lambda: any("Too late" in t for t in b.texts()))
            assert b.store.message("room", row["id"])["state"] == "given"
            other.go.set()
    run(go())


def test_a_quick_answer_shows_no_cancel(tmp_path):
    async def go():
        async with Bed(tmp_path, queued_after=0.05) as b:
            await busy(b)
            await b.chat.write(HERE, "ada", "steered")  # goes to the run that is on
            await asyncio.sleep(0.2)
            assert not cancels(b)
            b.agents["room"].go.set()
            await until(lambda: b.texts())
    run(go())


def test_a_cancel_button_works_after_a_restart(tmp_path):
    async def go():
        chat = MemoryChat({"room": {"ada"}, "other": {"ada"}})
        async with Bed(tmp_path, chat=chat, can=NO_STEER, queued_after=0.05) as b:
            await busy(b)
            await b.chat.write(HERE, "ada", "not this")
            await until(lambda: cancels(b))
        async with Bed(tmp_path, chat=chat, can=NO_STEER, queued_after=0.05) as b:
            await until(lambda: b.agents.get("room") and b.agents["room"].busy)
            # the first message runs again and took the second one along, or that one still waits: both must end without a dead button
            for ref in cancels(b):
                await b.chat.click(ref, "ada", "cancel")
            b.agents["room"].go.set()
            await until(lambda: not cancels(b) and "queued" not in b.states() and "given" not in b.states())
    run(go())


# --- voice ---
def sound(tmp_path, name="a.m4a"):
    (tmp_path / name).write_bytes(b"x")
    return tmp_path / name


def test_what_was_said_is_transcribed_once_and_the_next_session_knows_it(tmp_path):
    heard = []

    async def hear(path):
        heard.append(path)
        return "the code word is plum"

    async def go():
        async with Bed(tmp_path, answers=[Answer("x", "failed")], hear=hear) as b:
            await b.engine.on_event(Message(Ref(Place("room", "t1"), "1"), "ada", "ada", "", files=[sound(tmp_path)]))
            await until(lambda: b.states() == ["done"])
            asked = b.agents["room"].asked
            assert len(asked) == 2 and all("plum" in p for p, _, _ in asked) and len(heard) == 1  # also at the second try
            assert [r.place for r, (t, _) in b.chat.shown.items() if t.startswith("answer")] == [Place("room", "t1")]
            await b.chat.write(HERE, "ada", "!new")
            await until(lambda: b.store.session("room")["id"] is None)
            await b.chat.write(HERE, "ada", "what was it?")
            await until(lambda: "what was it?" in asked[-1][0])
            assert "(said) the code word is plum" in asked[-1][0].split("# New messages")[0]
    run(go())


@pytest.mark.parametrize("can", [NO_STEER, None])
def test_stop_can_be_said(tmp_path, can):
    async def hear(path):
        return "Stop."

    async def go():
        async with Bed(tmp_path, can=can, hear=hear) as b:
            await busy(b)
            await b.engine.on_event(Message(Ref(HERE, "77"), "ada", "ada", "", files=[sound(tmp_path)]))
            await until(lambda: "Stopped." in b.texts())
            await asyncio.sleep(0.1)
            assert set(b.states()) == {"done"} and len(b.agents["room"].asked) == 1
    run(go())


def test_the_stop_button_does_not_wait_for_a_long_recording(tmp_path):
    async def hear(path):
        await asyncio.sleep(60)

    async def go():
        async with Bed(tmp_path, hear=hear) as b:
            await b.engine.on_event(Message(Ref(HERE, "1"), "ada", "ada", "", files=[sound(tmp_path)]))
            await until(lambda: b.engine.lanes["room"].status)
            await b.chat.click(b.engine.lanes["room"].status, "ada", "stop")
            await until(lambda: b.texts() == ["Stopped."])
            assert not b.agents["room"].asked
    run(go())


# --- where an answer goes ---
def test_a_thread_is_answered_there_and_the_agent_knows_what_it_is_about(tmp_path):
    async def go():
        async with Bed(tmp_path) as b:
            await b.chat.write(HERE, "ada", "hello")
            await until(lambda: b.texts() == ["answer 1"])
            mine = next(r for r, (t, _) in b.chat.shown.items() if t == "answer 1")
            await b.chat.write(Place("room", mine.id), "ada", "why?")
            await until(lambda: len(b.texts()) == 2)
            assert list(b.chat.shown)[-1].place == Place("room", mine.id)
            assert '(in the thread under you: "answer 1")' in b.agents["room"].asked[1][0]
    run(go())


def test_only_the_private_part_goes_to_the_person_alone(tmp_path):
    async def go():
        async with Bed(tmp_path, answers=[block("Done.", private="Your salary is 5"), block(private="and 6")]) as b:
            b.chat.people["room"] = {"ada", "bob"}
            await b.chat.write(HERE, "ada", "x")
            await until(lambda: b.texts(DM))
            assert b.texts() == ["Done."] and b.texts(DM) == ["Your salary is 5"]
            await b.chat.write(HERE, "ada", "y")
            await until(lambda: len(b.texts(DM)) == 2)
            assert "privately" in b.texts()[-1]
            assert not any("salary" in t for *_, t in b.store.recent("room", 30))
    run(go())


def test_a_private_part_that_cannot_be_delivered_is_not_posted_in_the_channel(tmp_path):
    class NoDM(MemoryChat):
        async def private(self, user_id):
            raise ChatError("missing_scope")

    async def go():
        chat = NoDM({"room": {"ada", "bob"}})
        async with Bed(tmp_path, chat=chat, answers=[block("Done.", private="secret thing")]) as b:
            await b.chat.write(HERE, "ada", "x")
            await until(lambda: len(b.texts()) == 2)
            assert "could not be sent" in b.texts()[1] and not any("secret" in t for t, _ in chat.shown.values())
    run(go())


def test_two_people_in_one_run_need_to_be_told_apart(tmp_path):
    async def go():
        async with Bed(tmp_path, max_jobs=1) as b:
            b.chat.people["room"] = {"ada", "bob"}
            agent = await busy(b, place=THERE)
            b.answers = [block("Hm.", private="p", todo=[{"text": "whose?"}, {"text": "Bob's", "message": "2"}])]
            for i, who in (("1", "ada"), ("2", "bob")):
                await b.engine.on_event(Message(Ref(HERE, i), who, who, "x"))
            agent.go.set()
            await until(lambda: len(b.texts()) == 2)
            assert "can't tell for whom" in b.texts()[1] and "Not saved" in b.texts()[0] and not b.texts(DM)
            assert [c["text"] for c in b.store.commitments("bob")] == ["Bob's"] and not b.store.commitments("ada")
    run(go())


# --- to-dos ---
def test_a_todo_is_saved_confirmed_known_later_and_closed(tmp_path):
    async def go():
        answers = [block("Sure.", todo=[{"text": "Send the report", "due": "2027-01-31"}, {"text": "Call", "due": "soon"}]), "ok", block("Good.", done=[1, 99])]
        async with Bed(tmp_path, answers=answers) as b:
            await b.chat.write(HERE, "ada", "remind me")
            await until(lambda: b.texts())
            assert "📌 Saved as #1: Send the report (due 2027-01-31)" in b.texts()[0] and "'soon' is none" in b.texts()[0]
        async with Bed(tmp_path, answers=answers[1:]) as b:  # after a restart
            b.chat._n = 100
            await b.chat.write(HERE, "ada", "hi")
            await until(lambda: b.texts() == ["ok"])
            assert "#1 Send the report (due 2027-01-31)" in b.agents["room"].asked[0][0]
            await b.chat.write(HERE, "ada", "I sent it")
            await until(lambda: len(b.texts()) == 2)
            assert "Done: #1 Send the report" in b.texts()[1] and "no open #99" in b.texts()[1]
            assert [c["id"] for c in b.store.commitments("ada")] == [2]
    run(go())


def test_where_others_read_only_what_was_said_there_shows(tmp_path):
    async def go():
        async with Bed(tmp_path, answers=["a", block("b", dropped=[1])]) as b:
            b.store.commit_to("ada", "other", None, "the private one", None)
            b.store.commit_to("ada", "room", None, "the open one", None)
            b.chat.people["room"] = {"ada", "bob"}
            await b.chat.write(HERE, "ada", "x")
            await until(lambda: b.texts())
            asked = b.agents["room"].asked[0][0]
            assert "the open one" in asked and "the private one" not in asked
            await b.chat.write(HERE, "ada", "y")
            await until(lambda: len(b.texts()) == 2)
            assert "no open #1" in b.texts()[1] and len(b.store.commitments("ada")) == 2
            await b.chat.write(THERE, "ada", "z")  # here only she reads
            await until(lambda: b.texts(THERE))
            assert "the private one" in b.agents["other"].asked[0][0]
    run(go())


@pytest.mark.parametrize("bad", ['{"todo": "x"}', '{"done": ["x"]}', '{"todo": [1]}'])
def test_a_todo_that_cannot_be_read_stays_visible(bad):
    assert "```chat" in prompts.read_answer(f"hi\n```chat\n{bad}\n```").text


# --- routines: the file and the clock ---
PEOPLE = {"room": {"ada"}, "other": {"ada", "bob"}}


def plan(**more):
    r = {"channel": "room", "owner": "ada", "at": "07:45", "prompt": "Brief me.", **more}
    return json.dumps({"routines": {"briefing": r}})


@pytest.mark.parametrize("text, says", [
    ("routines: {a: {channel: room, owner: ada, at: 10:45, prompt: x}}", "needs quotes"),
    (plan(at="25:00"), "no time"), (plan(days="mon-xyz"), "no days"), (plan(owner="eve"), "not listed"), (plan(chanel="x"), "unknown: chanel"),
    (plan(zone="Mars/Base"), "briefing"), (plan(facts=["gossip"]), "facts can be"), (plan(check="ls | wc"), "list of words"), ("routines: [", "no YAML"),
    (json.dumps({"routines": {n: json.loads(plan())["routines"]["briefing"] for n in "ab"}}), "Make them one"),
    ("sources: {kb: {path: x, owner: ada}}", "max_age_hours")])
def test_a_plan_that_cannot_be_meant_is_refused(text, says):
    with pytest.raises(Wrong, match=says):
        read(text, PEOPLE)


def test_times_follow_the_zone_also_when_the_clocks_change():
    berlin = ZoneInfo("Europe/Berlin")
    r = read(plan(days="mon-fri", zone="Europe/Berlin"), PEOPLE).routines["briefing"]
    at = lambda *a: dt.datetime(*a, tzinfo=berlin).timestamp()  # noqa: E731
    assert r.last_due(at(2027, 3, 28, 12)) == at(2027, 3, 26, 7, 45)  # Sunday, the night of the change: Friday's
    assert r.next_due(at(2027, 3, 28, 12)) == at(2027, 3, 29, 7, 45)
    assert (at(2027, 3, 29, 7, 45) - at(2027, 3, 26, 7, 45)) / 3600 == 71


def clock(tmp_path, store, text=None):
    path = tmp_path / "routines.yaml"
    path.write_text(text or plan())
    return Routines(store, path, PEOPLE)


def test_due_once_made_up_for_after_an_outage_and_otherwise_noted_as_missed(tmp_path):
    async def go():
        store, got = Store(tmp_path / "e.db"), []
        r = clock(tmp_path, store)
        put = lambda m, lane: got.append(m)  # noqa: E731
        today = r.plan.routines["briefing"].last_due(time.time())
        await r.tick(put, today + 60)
        assert not got  # it was written into the file only now
        store.do("UPDATE meta SET value='0' WHERE key='routine:briefing'")
        day = 86400
        await r.tick(put, today + 60)
        await r.tick(put, today + 90)
        assert len(got) == 1
        await r.tick(put, today + day + 3600)       # an hour late, after an outage
        await r.tick(put, today + 2 * day + 8 * 3600)  # too late for a morning briefing
        assert len(got) == 2 and [x["result"] for x in store.rows("SELECT result FROM routine_runs ORDER BY due")] == ["woken", "woken", "missed"]
    run(go())


def test_a_broken_file_leaves_the_routines_that_were_there(tmp_path):
    async def go():
        r = clock(tmp_path, Store(tmp_path / "e.db"))
        (tmp_path / "routines.yaml").write_text("routines: [")
        r.reload()
        assert "briefing" in r.plan.routines and "no YAML" in r.trouble and "can't be read" in (await r._routines(r.plan.routines["briefing"]))[-1]
        (tmp_path / "routines.yaml").write_text(plan(prompt="Better."))
        r.reload()
        assert r.plan.routines["briefing"].prompt == "Better." and not r.trouble
    run(go())


@pytest.mark.parametrize("code, always, wakes, result", [("pass", False, 0, "nothing to do"), ("print('3 new issues')", False, 1, "woken"),
                                                         ("import sys; sys.exit('no token')", False, 1, "woken"), ("pass", True, 1, "woken")])
def test_a_check_wakes_nobody_for_nothing(tmp_path, code, always, wakes, result):
    async def go():
        store, got = Store(tmp_path / "e.db"), []
        r = clock(tmp_path, store, plan(check=[sys.executable, "-c", code], always=always))
        store.do("UPDATE meta SET value='0' WHERE key='routine:briefing'")
        await r.tick(lambda m, lane: got.append(m.text), r.plan.routines["briefing"].last_due(time.time()) + 1)
        assert len(got) == wakes and store.row("SELECT result FROM routine_runs")["result"] == result
        assert not wakes or always or "3 new issues" in got[0] or ("failed with 1" in got[0] and "no token" in got[0])
    run(go())


def test_a_check_that_hangs_is_ended(monkeypatch):
    monkeypatch.setattr(routines, "CHECK_WITHIN", 0.3)
    began = time.time()
    assert run(routines.call(("sleep", "30")))[0] == 124 and time.time() - began < 5


def test_sources_that_went_stale(tmp_path):
    async def go():
        kb = tmp_path / "kb"
        (kb / ".git").mkdir(parents=True)
        s = routines.Source("kb", "ada", kb, 3600)
        assert "empty" in await routines.stale(s)
        (kb / "a.md").write_text("x")
        assert await routines.stale(s) is None
        os.utime(kb / "a.md", (1, time.time() - 7200))
        (kb / ".git" / "FETCH_HEAD").write_text("x")
        assert "2 h ago" in await routines.stale(s)
        assert "not there" in await routines.stale(routines.Source("x", "ada", tmp_path / "no", 1))
        assert "ended with 3" in await routines.stale(routines.Source("x", "ada", command=(sys.executable, "-c", "raise SystemExit(3)")))
    run(go())


# --- routines in the engine ---
def soon(tmp_path, store, **more):
    """A briefing that was due a minute ago and has been known for long."""
    now = dt.datetime.fromtimestamp(time.time() - 60)
    r = clock(tmp_path, store, plan(at=now.strftime("%H:%M"), **more))
    store.do("UPDATE meta SET value='0' WHERE key='routine:briefing'")
    return r


def bed_with(tmp_path, text_more, **more):
    b = Bed(tmp_path, routine_every=0.03, **more)
    b.engine.routines = soon(tmp_path, b.store, **text_more)
    return b


def test_the_briefing_has_the_facts_of_the_moment_and_a_receipt(tmp_path):
    async def go():
        b = bed_with(tmp_path, {"facts": ["commitments", "routines", "work"]})
        b.store.commit_to("ada", "other", None, "Pay the bill", "2020-01-01")
        async with b:
            await until(lambda: b.texts() == ["answer 1"])
            asked = b.agents["room"].asked[0][0]
            assert "Brief me." in asked and "#1 Pay the bill (due 2020-01-01 OVERDUE)" in asked and "briefing (owner ada): latest running" in asked
            assert "a yes of its own" in asked
            await asyncio.sleep(0.2)
            assert len(b.agents["room"].asked) == 1  # once, however often the clock is looked at
            h = health(b.store, b.engine.routines.plan.routines["briefing"])
            assert h.last == "ok" and h.last_good and not h.late
    run(go())


def test_a_routine_does_not_mix_with_what_people_write(tmp_path):
    async def go():
        b = Bed(tmp_path, routine_every=0.03)
        async with b:
            agent = await busy(b)
            await soon(tmp_path, b.store).tick(b.engine._due)
            await b.chat.write(HERE, "ada", "a word more")
            await until(lambda: agent.steers)
            await asyncio.sleep(0.1)
            assert not any("Brief me." in t for _, t in agent.steers)
            agent.go.set()
            await until(lambda: len(agent.asked) == 2)
            assert "Brief me." in agent.asked[1][0] and "a word more" not in agent.asked[1][0].split("# New messages")[1]
    run(go())


def test_a_routine_that_keeps_failing_is_said_and_shows_as_late(tmp_path):
    async def go():
        b = bed_with(tmp_path, {}, answers=[Answer("no", "failed")] * 3)
        async with b:
            await until(lambda: any("Routine briefing failed 3 times" in t for t in b.texts()))
            r = b.engine.routines.plan.routines["briefing"]
            assert health(b.store, r).last == "failed" and health(b.store, r, time.time() + routines.GRACE).late
    run(go())


def test_a_routine_survives_a_restart_in_the_middle(tmp_path):
    async def go():
        async with bed_with(tmp_path, {"prompt": "wait"}) as b:
            await until(lambda: b.agents.get("room") and b.agents["room"].busy)
        async with bed_with(tmp_path, {"prompt": "wait"}) as b:
            await until(lambda: b.agents.get("room") and b.agents["room"].busy)
            b.agents["room"].go.set()
            await until(lambda: b.states() == ["done"])
            assert health(b.store, b.engine.routines.plan.routines["briefing"]).last == "ok" and len(b.texts()) == 1
    run(go())


# --- the file of an engine that is in use ---
def test_the_first_format_is_carried_over_with_a_copy(tmp_path):
    path = tmp_path / "e.db"
    with sqlite3.connect(path) as old:
        old.executescript(store_module.TABLES + "PRAGMA user_version=1;")
        old.execute("INSERT INTO inbox (channel, id, kind, lane, sender, name, text, sent) VALUES ('room','1','message','room','ada','ada','still here',5)")
    old.close()
    s = Store(path)
    assert s.message("room", "1")["text"] == "still here" and s.db.execute("PRAGMA user_version").fetchone()[0] == 2
    assert sqlite3.connect(f"{path}.v1").execute("SELECT text FROM inbox").fetchall() == [("still here",)] and os.stat(f"{path}.v1").st_mode & 0o77 == 0

    async def go():
        s.close()
        async with Bed(tmp_path) as b:
            await until(lambda: b.texts() == ["answer 1"])
    run(go())


def test_the_program_shows_the_receipts(tmp_path):
    (tmp_path / "routines.yaml").write_text(plan())
    cfg = {"engine": {"chat": "slack", "db": str(tmp_path / "e.db"), "channels": {"room": ["ada"]}, "agent": "claude", "routines": str(tmp_path / "routines.yaml")}}
    (tmp_path / "config.yaml").write_text(json.dumps(cfg))
    env = {**os.environ, "RROH_CONFIG": str(tmp_path / "config.yaml"), "RROH_ENV_FILE": str(tmp_path / "none")}
    call = lambda *a: subprocess.run([sys.executable, "-m", "engine", *a], cwd=ROOT, env=env, capture_output=True, text=True)  # noqa: E731
    assert call("--routines").returncode == 1
    s = Store(tmp_path / "e.db")
    r = call("--routines")
    assert r.returncode == 0 and "briefing (owner ada): latest never ran" in r.stdout, r.stderr
    s.do("UPDATE meta SET value='0'")
    assert call("--routines").returncode == 1  # it should have run by now
    (tmp_path / "routines.yaml").write_text(plan(owner="eve"))
    assert "eve is not listed" in call("--check").stderr
