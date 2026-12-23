"""Everything the engine must not forget, in one SQLite file: what came in, what goes out, runs, sessions, limits.

A message is `queued`, then `given` to a run, then `done` (or `gave_up`, or `deleted`). A run and its answer are settled in one
transaction, and the answer waits in `outbox` until the chat app has taken it. So a crash at any moment means late, not lost. The one
thing that can happen twice is sending a piece of an answer: if the crash comes between the app taking it and us writing that down.

One process per file: lock() sees to it. SQLite 3.35 or newer.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import sqlite3
import time
from pathlib import Path

from chat.base import Message, Place, Ref

VERSION = 1
TABLES = """
CREATE TABLE inbox (seq INTEGER PRIMARY KEY, channel TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL, thread TEXT, lane TEXT NOT NULL,
  sender TEXT, name TEXT, text TEXT NOT NULL, files TEXT NOT NULL DEFAULT '[]', sent REAL NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
  deleted INTEGER NOT NULL DEFAULT 0, run INTEGER, tries INTEGER NOT NULL DEFAULT 0, cut INTEGER NOT NULL DEFAULT 0,
  not_before REAL NOT NULL DEFAULT 0, UNIQUE (channel, id));
CREATE INDEX inbox_lane ON inbox (lane, state);
CREATE TABLE runs (id INTEGER PRIMARY KEY, lane TEXT NOT NULL, place TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'running', started REAL NOT NULL,
  ended REAL, pid INTEGER, began TEXT, status TEXT, model TEXT, suggested TEXT, tokens INTEGER, problem TEXT);
CREATE TABLE outbox (id INTEGER PRIMARY KEY, lane TEXT NOT NULL, run INTEGER, place TEXT NOT NULL, reply_to TEXT, kind TEXT NOT NULL,
  body TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]', state TEXT NOT NULL DEFAULT 'queued', tries INTEGER NOT NULL DEFAULT 0,
  not_before REAL NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE INDEX outbox_lane ON outbox (lane, state);
CREATE TABLE questions (channel TEXT NOT NULL, id TEXT NOT NULL, lane TEXT NOT NULL, text TEXT NOT NULL, options TEXT NOT NULL, answer TEXT,
  PRIMARY KEY (channel, id));
CREATE TABLE sessions (lane TEXT PRIMARY KEY, id TEXT, started REAL, last REAL, runs INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0,
  window INTEGER NOT NULL DEFAULT 0, rules TEXT, model TEXT, wants_new INTEGER NOT NULL DEFAULT 0);
CREATE TABLE handovers (id INTEGER PRIMARY KEY, lane TEXT NOT NULL, at REAL NOT NULL, why TEXT NOT NULL, summary TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE holds (provider TEXT PRIMARY KEY, until REAL NOT NULL, why TEXT NOT NULL, times INTEGER NOT NULL, at REAL NOT NULL, told TEXT NOT NULL DEFAULT '[]');
CREATE TABLE bookmarks (channel TEXT PRIMARY KEY, id TEXT NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


class InUse(Exception):
    pass


def place_text(p: Place) -> str:
    return json.dumps([p.channel, p.thread])


def place_from(s: str) -> Place:
    return Place(*json.loads(s))


def ref_text(r: Ref | None) -> str | None:
    return json.dumps([r.place.channel, r.place.thread, r.id]) if r else None


def ref_from(s: str | None) -> Ref | None:
    if not s:
        return None
    channel, thread, id = json.loads(s)
    return Ref(Place(channel, thread), id)


class Store:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))  # it holds conversations
        self.db = sqlite3.connect(self.path, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")  # also after a power cut
        have = self.db.execute("PRAGMA user_version").fetchone()[0]
        if have == 0:
            with self.all_or_nothing():
                for statement in TABLES.split(";\n"):
                    if statement.strip():
                        self.db.execute(statement)
                self.db.execute(f"PRAGMA user_version={VERSION}")
        elif have != VERSION:
            raise RuntimeError(f"{self.path} has the format {have}, this program knows {VERSION}")
        self._lock = None

    def lock(self) -> None:
        """Two engines on one file would do everything twice."""
        self._lock = open(f"{self.path}.lock", "w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise InUse(f"another engine is running on {self.path}") from None

    def close(self) -> None:
        self.db.close()
        if self._lock:
            self._lock.close()

    @contextlib.contextmanager
    def all_or_nothing(self):
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def rows(self, sql, *args) -> list[sqlite3.Row]:
        return self.db.execute(sql, args).fetchall()

    def row(self, sql, *args) -> sqlite3.Row | None:
        return self.db.execute(sql, args).fetchone()

    def do(self, sql, *args) -> int:
        return self.db.execute(sql, args).rowcount

    # --- coming in ---
    def add(self, m: Message, lane: str, kind: str = "message", state: str = "queued") -> bool:
        """True if it is new. The same message again changes nothing. A new one lets those try again that wait after a failure."""
        with self.all_or_nothing():
            new = self.do("INSERT OR IGNORE INTO inbox (channel, id, kind, thread, lane, sender, name, text, files, sent, state) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                          m.ref.place.channel, m.ref.id, kind, m.ref.place.thread, lane, m.sender_id, m.sender_name, m.text,
                          json.dumps([str(f) for f in m.files]), m.sent, state) == 1
            if new and state == "queued":
                self.do("UPDATE inbox SET not_before=0 WHERE lane=? AND state='queued'", lane)
        return new

    def message(self, channel: str, id: str):
        return self.row("SELECT * FROM inbox WHERE channel=? AND id=?", channel, id)

    def rewrite(self, channel: str, id: str, text: str) -> None:
        self.do("UPDATE inbox SET text=? WHERE channel=? AND id=?", text, channel, id)

    def delete(self, channel: str, id: str) -> None:
        """Gone means gone: the text too."""
        self.do("UPDATE inbox SET deleted=1, text='', files='[]', state=CASE state WHEN 'queued' THEN 'deleted' ELSE state END WHERE channel=? AND id=?", channel, id)

    def drop_before(self, lane: str, sent: float) -> int:
        return self.do("UPDATE inbox SET state='done' WHERE lane=? AND state='queued' AND sent<?", lane, sent)

    def next_time(self, lane: str) -> float | None:
        """When there is something to do here; None: nothing waits."""
        return self.row("SELECT min(not_before) t FROM inbox WHERE lane=? AND state='queued'", lane)["t"]

    def lanes(self) -> set[str]:
        return {r["lane"] for r in self.rows("SELECT lane FROM inbox WHERE state='queued' UNION SELECT lane FROM outbox WHERE state='queued' "
                                             "UNION SELECT lane FROM sessions WHERE id IS NOT NULL")}

    # --- runs ---
    def begin(self, lane: str) -> tuple[int, Place] | None:
        """A run for the oldest message that may be worked on now, in its thread."""
        first = self.row("SELECT * FROM inbox WHERE lane=? AND state='queued' AND not_before<=? ORDER BY sent, seq LIMIT 1", lane, time.time())
        if not first:
            return None
        place = Place(first["channel"], first["thread"])
        run = self.db.execute("INSERT INTO runs (lane, place, started) VALUES (?,?,?)", (lane, place_text(place), time.time())).lastrowid
        return run, place

    def take(self, lane: str, run: int, place: Place) -> list[sqlite3.Row]:
        """All that waits there, for this run, oldest first. Called again during the run: that is steering."""
        now = time.time()
        with self.all_or_nothing():
            found = self.rows("SELECT * FROM inbox WHERE lane=? AND channel=? AND thread IS ? AND state='queued' AND not_before<=? ORDER BY sent, seq",
                              lane, place.channel, place.thread, now)
            for r in found:
                self.do("UPDATE inbox SET state='given', run=?, tries=tries+1 WHERE seq=?", run, r["seq"])
        return found

    def give_back(self, run: int, only: int | None = None, cut: bool = False) -> None:
        """Not finished, and not its fault: back into the queue without counting the try. cut: work on it had begun."""
        self.do("UPDATE inbox SET state=CASE deleted WHEN 1 THEN 'deleted' ELSE 'queued' END, run=NULL, tries=tries-1, cut=max(cut,?) "
                "WHERE run=? AND state='given' AND (? IS NULL OR seq=?)", int(cut), run, only, only)

    def done(self, run: int, seqs) -> None:
        self.db.executemany("UPDATE inbox SET state='done' WHERE run=? AND seq=?", [(run, s) for s in seqs])

    def failed(self, run: int, tries: int, first: float, longest: float) -> str:
        """Try again later, each time later still; after `tries` times no more. Returns "again" or "gave_up"."""
        now, result = time.time(), "again"
        with self.all_or_nothing():
            for r in self.rows("SELECT * FROM inbox WHERE run=? AND state='given'", run):
                state = "deleted" if r["deleted"] else "gave_up" if r["tries"] >= tries else "queued"
                self.do("UPDATE inbox SET state=?, cut=1, run=NULL, not_before=? WHERE seq=?", state, now + min(longest, first * 2 ** (r["tries"] - 1)), r["seq"])
                result = "gave_up" if state == "gave_up" else result
        return result

    def end_run(self, run: int, state: str, problem: str | None = None, tokens: int = 0) -> None:
        self.do("UPDATE runs SET state=?, ended=?, problem=?, tokens=? WHERE id=?", state, time.time(), problem, tokens, run)

    def set_run(self, run: int, **what) -> None:
        self.do(f"UPDATE runs SET {', '.join(f'{k}=?' for k in what)} WHERE id=?", *what.values(), run)

    def cut_off(self) -> list[sqlite3.Row]:
        """Runs that were going when the engine died. Only right after lock(): nobody else can have them."""
        return self.rows("SELECT * FROM runs WHERE state IN ('running', 'handover')")

    # --- going out ---
    def put(self, lane: str, place: Place, kind: str, body: str, options=(), reply_to: str | None = None, run: int | None = None) -> None:
        self.do("INSERT INTO outbox (lane, run, place, reply_to, kind, body, options, created) VALUES (?,?,?,?,?,?,?,?)",
                lane, run, place_text(place), reply_to, kind, body, json.dumps(list(options)), time.time())

    def next_out(self, lane: str):
        return self.row("SELECT * FROM outbox WHERE lane=? AND state='queued' ORDER BY id LIMIT 1", lane)

    # --- sessions ---
    def session(self, lane: str) -> dict:
        r = self.row("SELECT * FROM sessions WHERE lane=?", lane)
        return dict(r) if r else {"lane": lane, "id": None, "runs": 0, "tokens": 0, "window": 0, "last": 0.0, "rules": None, "model": None, "wants_new": 0}

    def keep_session(self, lane: str, id: str, tokens: int, window: int, rules: str, model: str | None) -> None:
        now, old = time.time(), self.session(lane)
        same = old["id"] == id
        self.do("INSERT OR REPLACE INTO sessions (lane, id, started, last, runs, tokens, window, rules, model, wants_new) VALUES (?,?,?,?,?,?,?,?,?,?)",
                lane, id, old["started"] if same else now, now, old["runs"] + 1 if same else 1, tokens or (old["tokens"] if same else 0),
                window or old["window"], rules, model, old["wants_new"])

    def want_new(self, lane: str) -> None:
        self.do("UPDATE sessions SET wants_new=1 WHERE lane=?", lane)

    def end_session(self, lane: str, why: str, summary: str = "", text: str = "") -> None:
        with self.all_or_nothing():
            self.do("DELETE FROM sessions WHERE lane=?", lane)
            self.do("INSERT INTO handovers (lane, at, why, summary, text) VALUES (?,?,?,?,?)", lane, time.time(), why, summary, text)

    def handover(self, lane: str):
        """The last one that says something. One that failed doesn't make those before it worthless."""
        return self.row("SELECT * FROM handovers WHERE lane=? AND text<>'' ORDER BY id DESC LIMIT 1", lane)

    def last_end(self, lane: str):
        return self.row("SELECT * FROM handovers WHERE lane=? ORDER BY id DESC LIMIT 1", lane)

    def recent(self, lane: str, n: int) -> list[tuple[float, str, str, str]]:
        """The last n messages both ways, oldest first: (time, who, id, text)."""
        got = [(r["sent"], r["name"] or "?", r["id"], r["text"]) for r in self.rows(
            "SELECT * FROM inbox WHERE lane=? AND deleted=0 AND state IN ('done','gave_up') ORDER BY sent DESC LIMIT ?", lane, n)]
        said = [(r["created"], "you", "", r["body"]) for r in self.rows(
            "SELECT * FROM outbox WHERE lane=? AND kind IN ('text','question') AND state<>'failed' ORDER BY id DESC LIMIT ?", lane, n)]
        return sorted(got + said)[-n:]

    # --- limits ---
    def hold(self, provider: str):
        return self.row("SELECT * FROM holds WHERE provider=? AND until>?", provider, time.time())

    def set_hold(self, provider: str, why: str, until: float | None, first: float, longest: float) -> float:
        """Nothing starts for this provider before that time. Without a known end the wait grows with each try."""
        old, now = self.row("SELECT * FROM holds WHERE provider=?", provider), time.time()
        times = old["times"] + 1 if old else 1
        until = min(until + 5, now + 8 * 86400) if until and until > now else now + min(longest, first * 2 ** (times - 1))
        self.do("INSERT OR REPLACE INTO holds (provider, until, why, times, at, told) VALUES (?,?,?,?,?,?)", provider, until, why, times, now, old["told"] if old else "[]")
        return until

    def told(self, provider: str, lane: str) -> bool:
        """Whether this lane has heard of the hold already; from now on it has. One line for each outage."""
        r = self.row("SELECT told FROM holds WHERE provider=?", provider)
        lanes = json.loads(r["told"]) if r else []
        if lane in lanes:
            return True
        self.do("UPDATE holds SET told=? WHERE provider=?", json.dumps([*lanes, lane]), provider)
        return False

    def release(self, provider: str, run: int) -> None:
        """A run went well, so the outage is over. Unless that run began before the hold: then it says nothing about it."""
        self.do("DELETE FROM holds WHERE provider=? AND at<=(SELECT started FROM runs WHERE id=?)", provider, run)

    # --- bookmarks for the chat app: chat/base.py, Bookmarks ---
    def last(self, channel):
        r = self.row("SELECT id FROM bookmarks WHERE channel=?", channel)
        return r["id"] if r else None

    def mark(self, channel, id):
        self.do("INSERT OR REPLACE INTO bookmarks VALUES (?,?)", channel, id)

    def knows(self, channel, id):
        return self.message(channel, id) is not None

    def threads(self, channel):
        return [r["thread"] for r in self.rows("SELECT DISTINCT thread FROM inbox WHERE channel=? AND thread IS NOT NULL AND sent>?", channel, time.time() - 14 * 86400)]

    def waiting(self, channel):
        return [Ref(Place(channel, r["thread"]), r["id"]) for r in self.rows("SELECT * FROM inbox WHERE channel=? AND kind='message' AND state='queued'", channel)]

    # --- signs of life ---
    def beat(self) -> None:
        self.do("INSERT OR REPLACE INTO meta VALUES ('beat', ?)", str(time.time()))

    def last_beat(self) -> float:
        r = self.row("SELECT value FROM meta WHERE key='beat'")
        return float(r["value"]) if r else 0.0
