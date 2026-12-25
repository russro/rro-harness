"""Messages in, work done, answers out: one worker for each lane, and a lane is a channel (or a thread, if the settings say so).

    engine = Engine(chat, make_agent, Store("state/engine.db"), Settings(...))
    await engine.run()

chat: any ChatApp. make_agent(lane): a new Agent for this lane; every lane has its own, so one long job holds up nobody else.
What the agent can do decides what happens, never which one it is: without `can.sessions` each run starts fresh with the last messages,
without `can.steer` a message that comes during a run is the next turn. engine/README.md has the states and what is tried again when.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from loguru import logger

from agents.base import Agent, Answer
from agents.process import Tree, same_process, started
from chat.base import TOO_OLD, Button, ChatApp, ChatError, Click, Deleted, Edited, Event, Message, Place, Ref, Unreachable
from chat.outgoing import refuse
from engine import prompts
from engine.routines import Routines, commitment
from engine.store import Store, place_from, ref_from, ref_text

STOP = Button("Stop", "stop")
CANCEL = Button("Cancel", "cancel")
WORDS = {"stop": {"stop", "/stop", "!stop"}, "new": {"/new", "!new"}, "help": {"/help", "!help"}}  # Slack keeps "/..." for itself, so also "!"
HELP = ("Just write, also while I'm working. **stop** or the button ends what I'm doing, **!new** starts a new session "
        "(I note down what matters first). What has to wait shows **Cancel**, which takes back only that message.")
SOUND = {".ogg", ".mp3", ".m4a", ".wav", ".mp4", ".webm"}


@dataclass
class Settings:
    instructions: str | Callable[[str], str] = ""   # what the agent is and may do; or a function of the lane
    max_jobs: int = 2              # runs at the same time, all lanes together
    lane_per_thread: bool = False  # True: each thread has a worker and a session of its own
    status_every: float = 5        # seconds between two changes of the status message
    queued_after: float = 4        # seconds after which a message that has to wait says so, with a Cancel button
    routine_every: float = 20      # seconds between two looks at the clock
    # a session ends
    quiet_after: float = 55 * 60   # seconds without a message. A bit less than the provider's cache lasts, so that the handover is cheap
    max_tokens: int = 120_000      # or 60% of the model's window, if that is less
    max_runs: int = 25             # for agents that don't say how full they are
    recent: int = 30               # messages that a new session gets to see
    # trying again
    tries: int = 3                 # for each message
    first_wait: float = 60
    longest_wait: float = 1800
    hold_first: float = 900        # after a usage limit or a missing login without a known end
    hold_longest: float = 3600
    undelivered_for: float = 2 * 86400  # an answer that the chat app didn't take in that time is given up
    # files
    send_from: list | Callable[[str], list] = field(default_factory=list)  # folders that files may be sent from, or a function of the lane; empty: none
    secrets: list = field(default_factory=list)      # values that must not be in a file or an answer


class Engine:
    def __init__(self, chat: ChatApp, make_agent: Callable[[str], Agent], store: Store, settings: Settings | None = None,
                 hear: Callable[[Path], Awaitable[str | None]] | None = None, router: Callable[[list[str], str], str | None] | None = None,
                 route: bool = False, routines: Routines | None = None):
        """hear: from a recording to its text. router(texts, lane) -> a model's name, asked when a session starts.
        route=False: what it says is only written down (runs.suggested), to see whether it would be any good. True: it is used."""
        self.chat, self.make_agent, self.store, self.set = chat, make_agent, store, settings or Settings()
        self.hear, self.router, self.route = hear, router, route
        self.routines = routines
        self.hearing: dict[int, asyncio.Task] = {}  # seq of a message -> its recordings being turned into text
        self.lanes: dict[str, Lane] = {}
        self.slots = asyncio.Semaphore(self.set.max_jobs)
        self.working = 0
        self.side: set[asyncio.Task] = set()
        self.crash: asyncio.Future | None = None

    async def run(self) -> None:
        self.store.lock()
        self.crash = asyncio.get_running_loop().create_future()
        await self._recover()
        self.chat.changes, self.chat.bookmarks = True, self.store
        listener, beat = asyncio.create_task(self.chat.run(self.on_event)), asyncio.create_task(self._beat())
        clock = [asyncio.create_task(self._routines())] if self.routines else []
        for lane in self.store.lanes():
            self.lane(lane)
        try:
            await asyncio.wait({listener, beat, self.crash, *clock}, return_when=asyncio.FIRST_COMPLETED)
            for t in (listener, beat, self.crash, *clock):
                if t.done():
                    t.result()  # a crash must not go unnoticed: end, and let launchd or systemd start us again
        finally:
            tasks = [listener, beat, *clock, *self.hearing.values(), *(w.task for w in self.lanes.values()), *self.side]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)  # running agents are ended here, and their messages go back
            if self.crash.done() and not self.crash.cancelled():
                self.crash.exception()

    async def _beat(self):
        while True:
            self.store.beat()
            await asyncio.sleep(30)

    async def _routines(self):
        self.routines.recover()
        while True:
            try:
                await self.routines.tick(self._due)
            except Exception as e:  # the messages of people must not wait because of a routine
                logger.exception(f"[engine] routines: {e}")
            await asyncio.sleep(self.set.routine_every)

    def _due(self, m: Message, channel: str) -> None:
        if self.store.add(m, channel, "routine"):
            self.lane(channel).poke()

    async def _recover(self) -> None:
        """What was going on when the last engine died: end what still runs, and put its messages back."""
        for r in self.store.cut_off():
            if r["pid"] and await asyncio.to_thread(same_process, r["pid"], r["began"] or ""):
                logger.info(f"[engine] ending the agent that was left from run {r['id']}")
                await asyncio.to_thread(Tree.left_over(r["pid"]).end)
            if r["state"] == "handover":
                self.store.end_run(r["id"], "cut")  # the session is still there, and will be ended another time
                continue
            with self.store.all_or_nothing():
                result = self.store.failed(r["id"], self.set.tries, 0, 0)
                self.store.end_run(r["id"], "cut")
                if r["status"]:
                    self.store.put(r["lane"], place_from(r["place"]), "delete", r["status"])
                self.store.put(r["lane"], place_from(r["place"]), "text",
                               "I was interrupted several times at this, so I've stopped trying. Write again if you still want it." if result == "gave_up"
                               else "I was interrupted and am going on now.")

    def lane_of(self, place: Place) -> str:
        return f"{place.channel}/{place.thread}" if self.set.lane_per_thread and place.thread else place.channel

    def lane(self, name: str) -> "Lane":
        if name not in self.lanes:
            self.lanes[name] = Lane(self, name)
        return self.lanes[name]

    # --- what comes in. Only sorts and stores, never works ---
    async def on_event(self, event: Event) -> None:
        if isinstance(event, Click):
            await self._click(event)
        elif isinstance(event, Edited):
            self._edited(event)
        elif isinstance(event, Deleted):
            self._deleted(event)
        else:
            self._message(event)

    def _message(self, m: Message) -> None:
        lane = self.lane_of(m.ref.place)
        said = m.text.strip().lower()
        word = next((w for w, forms in WORDS.items() if said in forms and not m.files), None)
        if not self.store.add(m, lane, state="done" if word else "queued"):
            return  # the same event again
        worker = self.lane(lane)
        if word == "stop":
            if m.late:  # written while we were away: it means what was written before it, not what runs now
                self.store.drop_before(lane, m.sent)
                worker.tidy()
            elif not worker.stop():
                self.store.put(lane, m.ref.place, "text", "Nothing is running here.")
        elif word == "new":
            self.store.want_new(lane)
            self.store.put(lane, m.ref.place, "text", "OK, the next message starts a new session.")
        elif word == "help":
            self.store.put(lane, m.ref.place, "text", HELP)
        else:
            self.beside(self.chat.react(m.ref, "👀"))
            if self.hear and any(Path(f).suffix.lower() in SOUND for f in m.files):
                self.listen(self.store.message(m.ref.place.channel, m.ref.id), m.late)  # now, not at its turn: it may say "stop"
        worker.poke()

    async def _click(self, c: Click) -> None:
        if c.value == STOP.value:
            worker = next((w for w in self.lanes.values() if w.status == c.on), None)
            if worker:
                worker.stop()
            else:
                await self._try(self.chat.delete(c.on))  # left over from a run that is long gone
            return
        if c.value == CANCEL.value:
            await self._cancel(c)
            return
        channel = c.on.place.channel
        q = self.store.row("SELECT * FROM questions WHERE channel=? AND id=?", channel, c.on.id)
        options = json.loads(q["options"]) if q else []
        if not q or not c.value.isdigit() or int(c.value) >= len(options):
            await self._try(self.chat.send(c.on.place, TOO_OLD))
            return
        choice = options[int(c.value)]
        answer = Message(Ref(c.on.place, f"click:{c.on.id}"), c.user_id, c.user_name, f'[clicked "{choice}" on: "{q["text"]}"]')
        with self.store.all_or_nothing():
            if not self.store.add(answer, q["lane"], "click"):  # one question, one answer
                return
            self.store.do("UPDATE questions SET answer=? WHERE channel=? AND id=?", choice, channel, c.on.id)
        self.lane(q["lane"]).poke()
        await self._try(self.chat.edit(c.on, f"{q['text']}\n→ **{choice}** ({c.user_name})"))

    async def _cancel(self, c: Click) -> None:
        """Takes back the one message that the button belongs to, and nothing else."""
        r = self.store.row("SELECT * FROM inbox WHERE channel=? AND notice=?", c.on.place.channel, ref_text(c.on))
        if not r:
            await self._try(self.chat.delete(c.on))
        elif self.store.cancel(r["seq"]):
            self.store.do("UPDATE inbox SET notice=NULL WHERE seq=?", r["seq"])
            await self._try(self.chat.edit(c.on, f"Cancelled by {c.user_name}, I had not begun with it."))
            self.lane(r["lane"]).poke()
        else:
            self.lane(r["lane"]).tidy()
            if r["state"] == "given":
                await self._try(self.chat.send(c.on.place, "Too late to cancel: I'm working on it. **stop** ends it."))

    # --- voice ---
    def listen(self, r, late: bool = False) -> asyncio.Task:
        """The recordings of a message as text. One task for each message, whoever asks."""
        if r["seq"] not in self.hearing:
            t = self.hearing[r["seq"]] = asyncio.create_task(self._listen(r, late))
            t.add_done_callback(lambda _: self.hearing.pop(r["seq"], None))
        return self.hearing[r["seq"]]

    async def _listen(self, r, late: bool) -> list[str]:
        if r["heard"]:
            return [r["heard"]]
        texts, understood = [], True
        for f in json.loads(r["files"]):
            if Path(f).suffix.lower() not in SOUND:
                continue
            try:
                text = await asyncio.wait_for(self.hear(Path(f)), 300)
            except Exception as e:
                logger.warning(f"[engine] could not transcribe: {type(e).__name__}: {e}")
                text = None
            understood = understood and bool(text)
            texts.append(text or "(it could not be transcribed)")
        if understood:  # kept, so that a second try and the next session know it too
            self.store.do("UPDATE inbox SET heard=? WHERE seq=? AND deleted=0", "\n".join(texts), r["seq"])
        if not r["text"].strip() and " ".join(texts).strip(" .!").lower() == "stop":
            self._said_stop(r, late)
        return texts

    def _said_stop(self, r, late: bool) -> None:
        worker = self.lane(r["lane"])
        if late:
            self.store.drop_before(r["lane"], r["sent"])
        elif not worker.stop():
            self.store.put(r["lane"], Place(r["channel"], r["thread"]), "text", "Nothing is running here.")
        self.store.do("UPDATE inbox SET state='done' WHERE seq=? AND state='queued'", r["seq"])
        worker.poke()

    def _edited(self, e: Edited) -> None:
        old = self.store.message(e.ref.place.channel, e.ref.id)
        if not old or old["deleted"] or old["text"] == e.text or old["kind"] != "message":
            return
        with self.store.all_or_nothing():
            self.store.rewrite(old["channel"], old["id"], e.text)
            if old["state"] == "given":  # the agent has the old text
                self._tell(old, e.ref, "edit", f"[edited message {old['id']}, which you are working on. It now says:]\n{e.text}")
        self.lane(old["lane"]).poke()

    def _deleted(self, e: Deleted) -> None:
        old = self.store.message(e.ref.place.channel, e.ref.id)
        if not old or old["deleted"]:
            return
        worker = self.lane(old["lane"])
        with self.store.all_or_nothing():
            self.store.delete(old["channel"], old["id"])
            if old["state"] == "given" and worker.agent.can.steer:
                self._tell(old, e.ref, "deleted", f"[message {old['id']}, which you are working on, was deleted by its writer. Leave out what only it asked for.]")
        worker.tidy()
        worker.poke()

    def _tell(self, old, ref: Ref, what: str, text: str) -> None:
        mark = hashlib.sha256(text.encode()).hexdigest()[:10]
        self.store.add(Message(Ref(ref.place if ref.place.thread == old["thread"] else Place(old["channel"], old["thread"]), f"{what}:{old['id']}:{mark}"),
                               old["sender"], old["name"], text), old["lane"], what)

    # --- small helpers ---
    def beside(self, job) -> None:
        """Something that nobody has to wait for."""
        t = asyncio.ensure_future(self._try(job))
        self.side.add(t)
        t.add_done_callback(self.side.discard)

    async def _try(self, job):
        try:
            return await job
        except ChatError as e:
            logger.info(f"[engine] {e}")


class Lane:
    """One worker: its own agent, its own session, one run at a time."""

    def __init__(self, engine: Engine, name: str):
        self.e, self.store, self.set, self.name = engine, engine.store, engine.set, name
        self.agent = engine.make_agent(name)
        self.provider = self.agent.provider or self.agent.name
        self.wake = asyncio.Event()
        self.status: Ref | None = None
        self.running: tuple[int, Place] | None = None
        self.steered: dict[str, int] = {}  # key -> seq of the messages passed on during this run
        self.stopping = False
        self.showing = asyncio.Lock()  # one look at the Cancel buttons at a time
        self.task = asyncio.create_task(self._work())
        self.task.add_done_callback(self._ended)

    def _ended(self, task) -> None:
        if not task.cancelled() and task.exception() and self.e.crash and not self.e.crash.done():
            self.e.crash.set_exception(task.exception())

    def poke(self) -> None:
        self.wake.set()
        if self.running and self.agent.can.steer:
            self.e.beside(self._steer(*self.running))
        self.e.beside(self._announce())

    def tidy(self) -> None:
        self.e.beside(self._tidy())

    async def _announce(self) -> None:
        """Whatever still waits after a moment says so, each message with a Cancel button of its own."""
        await asyncio.sleep(self.set.queued_after)
        async with self.showing:
            for r in self.store.unannounced(self.name, time.time() - self.set.queued_after + 0.01):
                place = Place(r["channel"], r["thread"])
                if self.running and self.running[1] == place and self.agent.can.steer:
                    continue  # the run that is going on takes it up
                ref = (await self.e.chat.send(place, "In the queue, not begun yet.", [CANCEL], reply_to=r["id"]))[-1]
                self.store.do("UPDATE inbox SET notice=? WHERE seq=?", ref_text(ref), r["seq"])
        await self._tidy()  # its turn may have come meanwhile

    async def _tidy(self) -> None:
        async with self.showing:
            for r in self.store.old_notices(self.name):
                try:
                    await self.e.chat.delete(ref_from(r["notice"]))
                except ChatError:
                    self.store.put(self.name, Place(r["channel"], r["thread"]), "delete", r["notice"])
                self.store.do("UPDATE inbox SET notice=NULL WHERE seq=?", r["seq"])

    def _started(self, run: int, pid: int) -> None:
        self.store.set_run(run, pid=pid, began=started(pid))
        if self.stopping:  # somebody pressed Stop while it was starting, when there was nothing to end yet
            self.e.beside(self.agent.stop())

    def stop(self) -> bool:
        if not self.running:
            return False
        self.stopping = True
        self.e.beside(self.agent.stop())
        return True

    async def _work(self) -> None:
        self.e.beside(self._announce())  # after a start: buttons that are left, messages that wait
        while True:
            self.wake.clear()
            next_out = await self._deliver()
            hold, due = self.store.hold(self.provider), self.store.next_time(self.name)
            now = time.time()
            if hold and due is not None:
                await self._tell_of_hold(hold)
                times = [min(hold["until"], now + 60), next_out]  # it may be released from outside
            elif due is not None and due <= now:
                async with self.e.slots:
                    self.e.working += 1
                    try:
                        await self._run()
                    finally:
                        self.e.working -= 1
                continue
            else:
                s = self.store.session(self.name)
                quiet = s["last"] + self.set.quiet_after if s["id"] else None
                if s["id"] and not hold and (s["wants_new"] or quiet <= now):
                    async with self.e.slots:
                        await self._end_session("asked" if s["wants_new"] else "quiet")
                    continue
                times = [due, next_out, max(quiet, hold["until"]) if quiet and hold else quiet]
            wait = min((t for t in times if t is not None), default=None)
            try:
                await asyncio.wait_for(self.wake.wait(), None if wait is None else max(0.01, wait - time.time()))
            except asyncio.TimeoutError:
                pass

    # --- one run ---
    def _instructions(self) -> str:
        i = self.set.instructions
        return (i(self.name) if callable(i) else i) or "You are an assistant that people talk to in a chat."

    def _why_end(self, s: dict, rules: str) -> str | None:
        if s["wants_new"]:
            return "asked"
        if s["rules"] != rules:
            return "rules"
        return "big" if self._big(s) else None

    def _big(self, s: dict) -> bool:
        if self.agent.can.context_size:
            return s["tokens"] >= min(self.set.max_tokens, int(s["window"] * 0.6) or self.set.max_tokens)
        return s["runs"] >= self.set.max_runs

    async def _run(self) -> None:
        instructions, s = self._instructions(), self.store.session(self.name)
        rules = hashlib.sha256(f"{self.agent.name}\n{getattr(self.agent, 'model', '')}\n{instructions}\n{prompts.RULES}".encode()).hexdigest()[:16]
        if s["id"] and (why := self._why_end(s, rules)):
            if not await self._end_session(why):
                return
            s = self.store.session(self.name)
        begun = self.store.begin(self.name)
        if not begun:
            return
        run, place = begun
        self.stopping, self.steered = False, {}
        answer, first, clock = Answer("", "failed"), [], None
        try:
            first = self.store.take(self.name, run, place)
            self.tidy()
            self.running = begun  # from here on a Stop counts, and new messages may be passed on once the agent has started
            self.agent.on_start = lambda pid: self._started(run, pid)
            self.agent.step = ""
            try:
                self.status = (await self.e.chat.send(place, "Working · 0 s", [STOP]))[-1]
                self.store.set_run(run, status=ref_text(self.status))
                clock = asyncio.create_task(self._clock(self.status))
            except ChatError as e:  # no status is no reason not to work
                logger.info(f"[engine] {e}")
            new = [await self._compose(r) for r in first]
            fresh, ended = not s["id"], self.store.last_end(self.name)
            text = prompts.prompt(new, instructions if fresh else "", self.store.handover(self.name) if fresh else None,
                                  ended["why"] if fresh and ended and self.agent.can.sessions else "",
                                  self.store.recent(self.name, self.set.recent) if fresh else (), s["last"], any(r["cut"] for r in first), self._todo(first))
            model = self._model(run, [r["text"] for r in first]) if fresh else s["model"]
            if self.stopping:
                answer = Answer("", "stopped", s["id"])
            else:
                answer = await self._ask(text, s["id"], model)
                if self.stopping:
                    answer.problem = "stopped"
            self.running = None  # no await between the end of the agent and the settling of the run
            self._settle(run, place, first, answer, rules, model)
        except asyncio.CancelledError:  # we are being ended in good order: not a failure of anybody
            with self.store.all_or_nothing():
                self.store.give_back(run, cut=True)
                self.store.end_run(run, "shutdown")
            raise
        finally:
            self.running = None
            if clock:
                clock.cancel()
            status, self.status = self.status, None
            if status:
                try:
                    await self.e.chat.delete(status)
                except ChatError:  # a Stop button that does nothing must not stay
                    self.store.put(self.name, place, "delete", ref_text(status))
        for r in first:
            if r["kind"] == "message" and answer.problem != "limit":
                self.e.beside(self.e.chat.react(Ref(Place(r["channel"], r["thread"]), r["id"]), "⚠️" if answer.problem else "✅"))
        if answer.problem in ("failed", "limit", "login"):
            self.e.beside(self._announce())  # it waits again
        s = self.store.session(self.name)
        if s["id"] and not answer.problem and self._big(s):  # now, while the provider still has it in its cache
            await self._deliver()
            await self._end_session("big")

    async def _ask(self, text: str, session: str | None, model: str | None) -> Answer:
        try:
            return await self.agent.work(text, session, model)
        except OSError as e:  # the command isn't there, or the folder
            return Answer(f"{type(e).__name__}: {e}", "failed")

    def _model(self, run: int, texts: list[str]) -> str | None:
        """What the router says. Unless it is switched on, only for the record."""
        if not self.e.router:
            return None
        try:
            suggested = self.e.router(texts, self.name)
        except Exception as e:  # a hint must not stop the work
            logger.warning(f"[engine] router: {type(e).__name__}: {e}")
            return None
        used = suggested if self.e.route and self.agent.can.models else None
        self.store.set_run(run, suggested=suggested, model=used)
        return used

    def _settle(self, run: int, place: Place, first: list, a: Answer, rules: str, model: str | None) -> None:
        """What became of the run, all in one transaction: messages, session, answer."""
        put = lambda kind, body, options=(), reply=None: self.store.put(self.name, place, kind, body, options, reply, run)  # noqa: E731
        reply = next((r["id"] for r in reversed(first) if r["kind"] == "message"), None)
        with self.store.all_or_nothing():
            for key, seq in self.steered.items():
                if key not in a.read and a.problem != "stopped":  # passed on is not read
                    self.store.give_back(run, seq)
            if a.problem in ("limit", "login"):
                until = self.store.set_hold(self.provider, a.problem, a.resets_at, self.set.hold_first, self.set.hold_longest)
                logger.warning(f"[engine] {self.provider}: {a.problem}, nothing starts until {time.ctime(until)}")
                self.store.give_back(run, cut=True)
            elif a.problem == "failed":
                logger.warning(f"[engine] run {run} in {self.name} failed: {a.text[-500:]}")
                result = self.store.failed(run, self.set.tries, self.set.first_wait, self.set.longest_wait)
                if result == "gave_up" and first[0]["kind"] == "routine":
                    put("text", f"⚠️ {first[0]['name']} failed {self.set.tries} times, so it is left out this time.")
                elif result == "gave_up":
                    put("text", f"I tried this {self.set.tries} times and it didn't work, so I've stopped. Write again if you still want it.", reply=reply)
                elif max(r["tries"] for r in first) == 0:  # the first time. After that only the end is worth a line
                    put("text", "That didn't work. I'll try again by myself.", reply=reply)
                if self.store.session(self.name)["id"]:
                    self.store.end_session(self.name, "failed")
            else:
                self.store.release(self.provider, run)
                self.store.done(run, [r["seq"] for r in first] + list(self.steered.values()))
                if a.problem == "stopped":
                    put("text", "Stopped.")
                elif a.problem == "timeout":
                    put("text", "This took too long, so I ended it. Tell me to go on if you still want it.", reply=reply)
                else:
                    self._put_answer(put, a.text, reply, place, self._rows(first))
            # a new session that a limit ended before it began knows nothing, not even its instructions
            began = self.store.session(self.name)["id"] or not a.problem or a.tokens
            if a.session and began and self.agent.can.sessions and a.problem != "failed":
                self.store.keep_session(self.name, a.session, a.tokens, a.window, rules, model)
            self.store.end_run(run, a.problem or "ok", a.text[-500:] if a.problem == "failed" else None, a.tokens)

    def _send_from(self) -> list:
        allowed = self.set.send_from
        return allowed(self.name) if callable(allowed) else allowed

    # --- whose is what ---
    def _alone(self, person: str, channel: str) -> bool:
        return self.e.chat.people.get(channel) == {person}

    def _rows(self, first: list) -> dict:
        """ID -> message, for all that this run was given."""
        return {r["id"]: r for r in [*first, *(self.store.row("SELECT * FROM inbox WHERE seq=?", s) for s in self.steered.values())]}

    @staticmethod
    def _person(rows: dict, message: str = "") -> str | None:
        """Who it was. None if several people wrote and the agent didn't say which of them it means."""
        if message in rows:
            return rows[message]["sender"]
        people = {r["sender"] for r in rows.values()}
        return people.pop() if len(people) == 1 else None

    def _todo(self, first: list) -> list[str]:
        """What is open for those who wrote. Where others read along, only what was said there."""
        who = {(r["sender"], r["name"], r["channel"]) for r in first if r["kind"] == "message"}
        return [f"{name}: {commitment(c)}" for person, name, channel in sorted(who, key=str)
                for c in self.store.commitments(person, None if self._alone(person, channel) else channel)[:30]]

    def _keep(self, said: prompts.Said, rows: dict, channel: str, clean) -> list[str]:
        """Write the to-dos down and say so. In one transaction with the answer: if the person reads "saved", it is."""
        out = []
        for t in said.todo:
            text, due = clean(t["text"])[:500], t["due"] or None
            person = self._person(rows, t["message"])
            if not person:
                out.append(f"⚠️ Not saved, because I can't tell whose it is: {text}")
                continue
            try:
                due = due and time.strftime("%Y-%m-%d", time.strptime(due, "%Y-%m-%d"))
            except ValueError:
                due = None
            source = t["message"] if t["message"] in rows else next(reversed(rows))
            number = self.store.commit_to(person, channel, source, text, due)
            out.append(f"📌 Saved as #{number}: {text}" + (f" (due {due})" if due else f" (no date: {t['due']!r} is none I can read)" if t["due"] else ""))
        person = self._person(rows)
        for state, numbers, sign in (("done", said.done, "☑️ Done"), ("dropped", said.dropped, "Dropped")):
            for n in numbers:
                r = person and self.store.close_commitment(n, person, None if self._alone(person, channel) else channel, state)
                out.append(f"{sign}: #{n} {r['text']}" if r else f"⚠️ There is no open #{n} here, so nothing changed.")
        return out

    def _put_answer(self, put, text: str, reply: str | None, place: Place, rows: dict) -> None:
        said = prompts.read_answer(text)
        hidden = [s for s in self.set.secrets if len(s) >= 8]
        clean = lambda t: _without(t, hidden)  # noqa: E731
        kept, private, person = self._keep(said, rows, place.channel, clean), clean(said.private), self._person(rows)
        if private and person and self._alone(person, place.channel):  # nobody else reads here
            said.text, private = f"{said.text}\n\n{said.private}".strip(), ""
        if private and not said.text:
            said.text = "I've written to you privately." if person else ""
        if said.text or kept or not (said.files or said.ask or private):
            put("text", "\n\n".join(t for t in (clean(said.text), "\n".join(kept)) if t) or "(no answer)", reply=reply)
        if private and person:
            put("private", private, [person])
        elif private:
            put("text", "⚠️ I have something private, but several people wrote and I can't tell for whom it is. Ask me again, one of you.")
        for f in said.files:
            why = refuse(f, self._send_from(), hidden)
            put("text", f"📎 {Path(f).name} was not sent: {why}.") if why else put("file", str(Path(f).expanduser().resolve()))
        if said.ask:
            put("question", clean(said.ask), said.options)

    # --- during a run ---
    async def _compose(self, r) -> str:
        files, heard, text = json.loads(r["files"]), [], r["text"]
        if self.e.hear and any(Path(f).suffix.lower() in SOUND for f in files):
            task = self.e.listen(r)
            while not task.done() and not self.stopping:  # Stop must not wait for the end of a long recording
                await asyncio.wait({task}, timeout=0.2)
            heard = task.result() if task.done() and not task.cancelled() else []
        if r["kind"] == "routine" and self.e.routines:
            text += "\n\n" + await self.e.routines.facts(r["id"])
        under = self.store.said_in(r["channel"], r["thread"]) if r["thread"] else None
        return prompts.one(r["name"] or "?", r["id"], r["sent"], text, files, heard, r["thread"], under)

    async def _steer(self, run: int, place: Place) -> None:
        if not self.agent.group:  # not started yet, or over: the queue has it
            return
        for r in self.store.take(self.name, run, place):
            key, passed = f"{r['channel']}:{r['id']}", False
            self.steered[key] = r["seq"]
            try:
                text = prompts.steered(await self._compose(r))
                passed = self.running == (run, place) and await self.agent.steer(key, text)
            finally:
                if not passed:
                    self.steered.pop(key, None)
                    self.store.give_back(run, r["seq"])
                    self.wake.set()

    async def _clock(self, status: Ref) -> None:
        began = time.monotonic()
        while True:
            await asyncio.sleep(max(self.set.status_every, self.e.working * self.e.chat.edit_gap))
            if self.running and self.agent.can.steer:  # what came in before the agent had started
                await self._steer(*self.running)
            s = int(time.monotonic() - began)
            step = f"\n{self.agent.step[:150]}" if self.agent.step else ""
            await self.e._try(self.e.chat.edit(status, f"Working · {f'{s // 60} min {s % 60} s' if s >= 60 else f'{s} s'}{step}", [STOP]))

    # --- sessions ---
    async def _end_session(self, why: str) -> bool:
        """The old session writes down what the next one needs. False: a limit is in the way, so it stays as it is."""
        s, summary, text = self.store.session(self.name), "", ""
        if s["runs"] and self.agent.can.sessions:
            run = self.store.db.execute("INSERT INTO runs (lane, place, state, started) VALUES (?,?,'handover',?)", (self.name, "[]", time.time())).lastrowid
            self.agent.on_start = lambda pid: self.store.set_run(run, pid=pid, began=started(pid))
            a = await self._ask(prompts.HANDOVER % prompts.WHY[why], s["id"], s["model"])
            self.store.end_run(run, "handover " + (a.problem or "ok"), tokens=a.tokens)
            if a.problem in ("limit", "login"):
                self.store.set_hold(self.provider, a.problem, a.resets_at, self.set.hold_first, self.set.hold_longest)
                return False
            if h := prompts.Handover.read(a.text) if not a.problem else None:
                summary, text = h.summary, h.text
            else:
                logger.warning(f"[engine] no handover in {self.name}: {a.problem or 'the answer had no SUMMARY line'}")
        self.store.end_session(self.name, why, summary, text)
        return True

    async def _tell_of_hold(self, hold) -> None:
        if self.store.told(self.provider, self.name):
            return
        r = self.store.row("SELECT * FROM inbox WHERE lane=? AND state='queued' ORDER BY sent DESC LIMIT 1", self.name)
        when = time.strftime("%H:%M" if hold["until"] - time.time() < 86400 else "%A %H:%M", time.localtime(hold["until"]))
        self.store.put(self.name, Place(r["channel"], r["thread"]), "text",
                       f"The usage limit is reached. I'll go on by myself at about {when}. Your messages stay in the queue." if hold["why"] == "limit" else
                       "The agent has to be logged in again on its computer. Your messages stay in the queue; I look again from time to time.")
        await self._deliver()

    # --- what goes out ---
    async def _deliver(self) -> float | None:
        """Send what waits, in order. Returns when to try again, or None if everything is out."""
        while r := self.store.next_out(self.name):
            if r["not_before"] > time.time():
                return r["not_before"]
            try:
                await self._send(r)
                state = "sent"
            except Unreachable as e:
                if time.time() - r["created"] < self.set.undelivered_for:
                    at = time.time() + min(300, 5 * 2 ** min(r["tries"], 6))
                    self.store.do("UPDATE outbox SET tries=tries+1, not_before=? WHERE id=?", at, r["id"])
                    return at
                logger.error(f"[engine] given up after {r['tries']} tries: {e}")
                state = "failed"
            except ChatError as e:  # refused: it would be refused again
                logger.error(f"[engine] not delivered: {e}")
                state = "failed"
            self.store.do("UPDATE outbox SET state=? WHERE id=?", state, r["id"])
            if state == "failed" and r["kind"] != "delete" and not r["body"].startswith("⚠️"):
                self.store.put(self.name, place_from(r["place"]), "text", "⚠️ A part of my answer could not be sent. It is stored on my computer.", run=r["run"])
        return None

    async def _send(self, r) -> None:
        place, chat = place_from(r["place"]), self.e.chat
        if r["kind"] == "delete":
            await chat.delete(ref_from(r["body"]))
        elif r["kind"] == "file":
            if why := refuse(r["body"], self._send_from(), self.set.secrets):  # it may have changed since
                raise ChatError(f"{r['body']}: {why}")
            await chat.send_file(place, Path(r["body"]))
        elif r["kind"] == "question":
            options = json.loads(r["options"])
            ref = (await chat.send(place, r["body"], [Button(o, str(i)) for i, o in enumerate(options)]))[-1]
            self.store.do("INSERT OR REPLACE INTO questions (channel, id, lane, text, options) VALUES (?,?,?,?,?)",
                          ref.place.channel, ref.id, self.name, r["body"], r["options"])
        elif r["kind"] == "private":
            await chat.send(await chat.private(json.loads(r["options"])[0]), r["body"])
        else:
            ref = (await chat.send(place, r["body"], reply_to=r["reply_to"]))[0]
        if r["kind"] in ("text", "question"):  # somebody may open a thread under it
            self.store.do("UPDATE outbox SET sent_id=? WHERE id=?", ref.id, r["id"])


def _without(text: str, secrets: list[str]) -> str:
    for s in secrets:
        text = text.replace(s, "(removed)")
    return text
