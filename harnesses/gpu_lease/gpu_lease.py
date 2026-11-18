"""Cooperative GPU leases for agents sharing GPU nodes.

A lease is a row (node, gpu) -> holder until expires_at. It is advisory: it only works if every
agent acquires before launching and releases when done. It does not see processes that never
took a lease (another user's job); check `nvidia-smi` before you launch on a card.

SQLite does the locking: acquire runs in a BEGIN IMMEDIATE transaction, so two agents racing for
the same card serialize on the database write lock and exactly one wins.

CLI (repo root):
    uv run python harnesses/gpu_lease/gpu_lease.py list [--all]
    uv run python harnesses/gpu_lease/gpu_lease.py free [--node gpu-node-1]
    uv run python harnesses/gpu_lease/gpu_lease.py acquire --node gpu-node-1 --gpu 3 --holder my-project-exp [--ttl 6h] [--note "sweep A"]
    uv run python harnesses/gpu_lease/gpu_lease.py renew   --node gpu-node-1 --gpu 3 --holder my-project-exp [--ttl 6h]
    uv run python harnesses/gpu_lease/gpu_lease.py release --node gpu-node-1 --gpu 3 --holder my-project-exp
    uv run python harnesses/gpu_lease/gpu_lease.py reap      # drop expired leases (cron every 5 min)
Exit 0 = OK, 1 = DENIED. --holder defaults to $RROH_AGENT_NAME.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import config  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS leases (
    node        TEXT    NOT NULL,
    gpu         INTEGER NOT NULL,
    holder      TEXT    NOT NULL,
    acquired_at REAL    NOT NULL,
    expires_at  REAL    NOT NULL,
    note        TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (node, gpu)
);
CREATE TABLE IF NOT EXISTS lease_log (
    ts     REAL NOT NULL,
    event  TEXT NOT NULL,
    node   TEXT NOT NULL,
    gpu    INTEGER NOT NULL,
    holder TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
"""


@dataclass
class Lease:
    node: str
    gpu: int
    holder: str
    acquired_at: float
    expires_at: float
    note: str = ""

    @property
    def card(self) -> str:
        return f"{self.node}:{self.gpu}"


def parse_duration(s: str | int | float) -> float:
    """'90' / '90s' / '30m' / '6h' / '1d' -> seconds."""
    if isinstance(s, (int, float)):
        return float(s)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", str(s).lower())
    if not m:
        raise ValueError(f"bad duration {s!r} (use 90, 90s, 30m, 6h, 1d)")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


class LeaseDB:
    """One connection per instance. Use one instance per process/thread."""

    def __init__(
        self,
        path: str | Path,
        nodes: dict[str, int],
        default_ttl_s: float = 21600,
        max_ttl_s: float = 0,
        max_per_holder: int = 0,
        clock=time.time,
    ):
        self.nodes, self.clock = nodes, clock
        self.default_ttl_s, self.max_ttl_s, self.max_per_holder = default_ttl_s, max_ttl_s, max_per_holder
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: we issue BEGIN IMMEDIATE ourselves.
        self.conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # -- helpers

    def _check_card(self, node: str, gpu: int) -> str | None:
        if node not in self.nodes:
            return f"unknown node {node!r} (known: {', '.join(self.nodes) or 'none'})"
        if not 0 <= gpu < self.nodes[node]:
            return f"{node} has gpus 0..{self.nodes[node] - 1}, not {gpu}"
        return None

    def _ttl(self, ttl_s: float | None) -> float:
        ttl = self.default_ttl_s if ttl_s is None else ttl_s
        if ttl <= 0:
            raise ValueError("ttl must be > 0")
        return min(ttl, self.max_ttl_s) if self.max_ttl_s else ttl

    def _get(self, node: str, gpu: int) -> Lease | None:
        row = self.conn.execute(
            "SELECT node, gpu, holder, acquired_at, expires_at, note FROM leases WHERE node=? AND gpu=?",
            (node, gpu),
        ).fetchone()
        return Lease(*row) if row else None

    def _log(self, event: str, node: str, gpu: int, holder: str, detail: str = "") -> None:
        self.conn.execute(
            "INSERT INTO lease_log VALUES (?,?,?,?,?,?)", (self.clock(), event, node, gpu, holder, detail)
        )

    def _txn(self):
        return _Txn(self.conn)

    # -- operations: each returns (ok, reason)

    def acquire(self, node: str, gpu: int, holder: str, ttl_s: float | None = None, note: str = "") -> tuple[bool, str]:
        if err := self._check_card(node, gpu):
            return False, err
        ttl, now = self._ttl(ttl_s), self.clock()
        with self._txn():
            cur = self._get(node, gpu)
            if cur and cur.expires_at <= now:  # expired: anyone may take it
                self.conn.execute("DELETE FROM leases WHERE node=? AND gpu=?", (node, gpu))
                self._log("expired", node, gpu, cur.holder, "taken over on acquire")
                cur = None
            if cur and cur.holder != holder:
                return False, f"held by {cur.holder} until {_iso(cur.expires_at)}" + (f" ({cur.note})" if cur.note else "")
            if cur:  # same holder: idempotent, extend
                self.conn.execute(
                    "UPDATE leases SET expires_at=?, note=? WHERE node=? AND gpu=?",
                    (now + ttl, note or cur.note, node, gpu),
                )
                self._log("reacquire", node, gpu, holder)
                return True, f"already yours, extended to {_iso(now + ttl)}"
            if self.max_per_holder:
                n = self.conn.execute(
                    "SELECT COUNT(*) FROM leases WHERE holder=? AND expires_at>?", (holder, now)
                ).fetchone()[0]
                if n >= self.max_per_holder:
                    return False, f"{holder} already holds {n} cards (max_per_holder={self.max_per_holder})"
            self.conn.execute("INSERT INTO leases VALUES (?,?,?,?,?,?)", (node, gpu, holder, now, now + ttl, note))
            self._log("acquire", node, gpu, holder, note)
        return True, f"leased {node}:{gpu} to {holder} until {_iso(now + ttl)}"

    def renew(self, node: str, gpu: int, holder: str, ttl_s: float | None = None) -> tuple[bool, str]:
        ttl, now = self._ttl(ttl_s), self.clock()
        with self._txn():
            cur = self._get(node, gpu)
            if not cur or cur.holder != holder:
                return False, "no lease of yours on that card"
            if cur.expires_at <= now:
                # Someone may already have looked at it as free. Make the holder re-acquire.
                return False, f"lease expired at {_iso(cur.expires_at)}; acquire again"
            self.conn.execute("UPDATE leases SET expires_at=? WHERE node=? AND gpu=?", (now + ttl, node, gpu))
            self._log("renew", node, gpu, holder)
        return True, f"renewed until {_iso(now + ttl)}"

    def release(self, node: str, gpu: int, holder: str, force: bool = False) -> tuple[bool, str]:
        with self._txn():
            cur = self._get(node, gpu)
            if not cur:
                return False, "no lease on that card"
            if cur.holder != holder and not force:
                return False, f"held by {cur.holder}, not {holder} (use --force only for a dead holder)"
            self.conn.execute("DELETE FROM leases WHERE node=? AND gpu=?", (node, gpu))
            self._log("release" if not force else "force-release", node, gpu, holder, f"was {cur.holder}")
        return True, f"released {node}:{gpu}"

    def reap(self) -> list[Lease]:
        """Delete expired leases, return them."""
        now = self.clock()
        with self._txn():
            rows = [Lease(*r) for r in self.conn.execute(
                "SELECT node, gpu, holder, acquired_at, expires_at, note FROM leases WHERE expires_at<=?", (now,)
            )]
            for l in rows:
                self.conn.execute("DELETE FROM leases WHERE node=? AND gpu=?", (l.node, l.gpu))
                self._log("reap", l.node, l.gpu, l.holder)
        return rows

    def list(self, include_expired: bool = False) -> list[Lease]:
        q = "SELECT node, gpu, holder, acquired_at, expires_at, note FROM leases"
        args: tuple = ()
        if not include_expired:
            q, args = q + " WHERE expires_at>?", (self.clock(),)
        return [Lease(*r) for r in self.conn.execute(q + " ORDER BY node, gpu", args)]

    def free(self, node: str | None = None) -> list[tuple[str, int]]:
        held = {(l.node, l.gpu) for l in self.list()}
        return [(n, g) for n, count in self.nodes.items() if node in (None, n)
                for g in range(count) if (n, g) not in held]


class _Txn:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type, *_):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def nodes_from_config(cfg: dict | None = None) -> dict[str, int]:
    return {n["name"]: int(n.get("gpus", 0)) for n in config.get("hosts.gpu_nodes", [], cfg) or []}


def db_from_config(cfg: dict | None = None) -> LeaseDB:
    return LeaseDB(
        config.path("gpu_lease.db", "data/gpu_lease.db", cfg),
        nodes_from_config(cfg),
        default_ttl_s=parse_duration(config.get("gpu_lease.default_ttl_s", 21600, cfg)),
        max_ttl_s=parse_duration(config.get("gpu_lease.max_ttl_s", 0, cfg)),
        max_per_holder=int(config.get("gpu_lease.max_per_holder", 0, cfg)),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["acquire", "renew", "release", "list", "free", "reap"])
    ap.add_argument("--node")
    ap.add_argument("--gpu", type=int)
    ap.add_argument("--holder", default=os.environ.get("RROH_AGENT_NAME", ""))
    ap.add_argument("--ttl", help="e.g. 90m, 6h (default gpu_lease.default_ttl_s)")
    ap.add_argument("--note", default="")
    ap.add_argument("--force", action="store_true", help="release someone else's lease")
    ap.add_argument("--all", action="store_true", help="list: include expired")
    a = ap.parse_args(argv)
    db = db_from_config()

    if a.cmd in ("acquire", "renew", "release"):
        if not (a.node and a.gpu is not None and a.holder):
            ap.error("--node, --gpu and --holder (or $RROH_AGENT_NAME) are required")
        ttl = parse_duration(a.ttl) if a.ttl else None
        ok, why = {
            "acquire": lambda: db.acquire(a.node, a.gpu, a.holder, ttl, a.note),
            "renew": lambda: db.renew(a.node, a.gpu, a.holder, ttl),
            "release": lambda: db.release(a.node, a.gpu, a.holder, a.force),
        }[a.cmd]()
        print(("OK " if ok else "DENIED ") + why)
        return 0 if ok else 1
    if a.cmd == "reap":
        for l in db.reap():
            print(f"REAPED {l.card} {l.holder} (expired {_iso(l.expires_at)})")
        return 0
    if a.cmd == "free":
        for n, g in db.free(a.node):
            print(f"{n}:{g}")
        return 0
    now = time.time()
    for l in db.list(include_expired=a.all):
        state = "EXPIRED" if l.expires_at <= now else f"{int((l.expires_at - now) // 60)}m left"
        print(f"{l.card:20} {l.holder:24} until {_iso(l.expires_at)} ({state}) {l.note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
