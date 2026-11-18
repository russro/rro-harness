"""gpu_lease: acquire/release/renew/reap, expiry, double-acquire refusal, cross-connection races."""

import threading

import pytest

from harnesses.gpu_lease.gpu_lease import LeaseDB, nodes_from_config, parse_duration

NODES = {"gpu-node-1": 4, "gpu-node-2": 2}


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "data" / "gpu_lease.db"


def mk(db_path, clock, **kw):
    return LeaseDB(db_path, NODES, default_ttl_s=3600, clock=clock, **kw)


def test_acquire_and_list(db_path, clock):
    db = mk(db_path, clock)
    ok, why = db.acquire("gpu-node-1", 0, "agent-a", note="sweep")
    assert ok, why
    [l] = db.list()
    assert (l.card, l.holder, l.note) == ("gpu-node-1:0", "agent-a", "sweep")
    assert l.expires_at == clock.t + 3600


def test_double_acquire_refused(db_path, clock):
    db = mk(db_path, clock)
    assert db.acquire("gpu-node-1", 0, "agent-a")[0]
    ok, why = db.acquire("gpu-node-1", 0, "agent-b")
    assert not ok and "held by agent-a" in why


def test_reacquire_by_same_holder_extends(db_path, clock):
    db = mk(db_path, clock)
    db.acquire("gpu-node-1", 0, "agent-a")
    clock.t += 1000
    ok, why = db.acquire("gpu-node-1", 0, "agent-a")
    assert ok and "already yours" in why
    assert db.list()[0].expires_at == clock.t + 3600


@pytest.mark.parametrize("node,gpu", [("gpu-node-9", 0), ("gpu-node-2", 2), ("gpu-node-1", -1)])
def test_unknown_card(db_path, clock, node, gpu):
    ok, _ = mk(db_path, clock).acquire(node, gpu, "a")
    assert not ok


def test_expiry_lets_another_holder_in(db_path, clock):
    db = mk(db_path, clock)
    db.acquire("gpu-node-1", 1, "agent-a", ttl_s=60)
    clock.t += 59
    assert not db.acquire("gpu-node-1", 1, "agent-b")[0]
    clock.t += 1  # expires_at <= now
    assert db.list() == []
    assert len(db.list(include_expired=True)) == 1
    ok, _ = db.acquire("gpu-node-1", 1, "agent-b")
    assert ok and db.list()[0].holder == "agent-b"


def test_renew(db_path, clock):
    db = mk(db_path, clock)
    db.acquire("gpu-node-1", 0, "agent-a", ttl_s=100)
    clock.t += 50
    assert db.renew("gpu-node-1", 0, "agent-a", ttl_s=100)[0]
    assert db.list()[0].expires_at == clock.t + 100
    assert not db.renew("gpu-node-1", 0, "agent-b")[0]  # not yours
    clock.t += 200
    ok, why = db.renew("gpu-node-1", 0, "agent-a")
    assert not ok and "expired" in why  # can't resurrect an expired lease


def test_release(db_path, clock):
    db = mk(db_path, clock)
    db.acquire("gpu-node-1", 0, "agent-a")
    assert not db.release("gpu-node-1", 0, "agent-b")[0]
    assert db.release("gpu-node-1", 0, "agent-b", force=True)[0]
    assert db.list() == []
    assert not db.release("gpu-node-1", 0, "agent-a")[0]  # nothing to release


def test_reap(db_path, clock):
    db = mk(db_path, clock)
    db.acquire("gpu-node-1", 0, "a", ttl_s=10)
    db.acquire("gpu-node-1", 1, "b", ttl_s=1000)
    clock.t += 11
    reaped = db.reap()
    assert [l.card for l in reaped] == ["gpu-node-1:0"]
    assert [l.card for l in db.list(include_expired=True)] == ["gpu-node-1:1"]
    assert db.reap() == []
    events = [r[0] for r in db.conn.execute("SELECT event FROM lease_log ORDER BY ts, rowid")]
    assert events == ["acquire", "acquire", "reap"]


def test_free(db_path, clock):
    db = mk(db_path, clock)
    db.acquire("gpu-node-2", 0, "a")
    assert db.free("gpu-node-2") == [("gpu-node-2", 1)]
    assert len(db.free()) == 5


def test_ttl_clamped_to_max(db_path, clock):
    db = mk(db_path, clock, max_ttl_s=600)
    db.acquire("gpu-node-1", 0, "a", ttl_s=99999)
    assert db.list()[0].expires_at == clock.t + 600


def test_max_per_holder(db_path, clock):
    db = mk(db_path, clock, max_per_holder=2)
    assert db.acquire("gpu-node-1", 0, "a")[0]
    assert db.acquire("gpu-node-1", 1, "a")[0]
    ok, why = db.acquire("gpu-node-1", 2, "a")
    assert not ok and "max_per_holder" in why
    assert db.acquire("gpu-node-1", 2, "b")[0]
    assert db.acquire("gpu-node-1", 0, "a")[0]  # re-acquire of an owned card is not a new card


def test_two_connections_see_each_other(db_path, clock):
    a, b = mk(db_path, clock), mk(db_path, clock)
    assert a.acquire("gpu-node-1", 3, "agent-a")[0]
    ok, why = b.acquire("gpu-node-1", 3, "agent-b")
    assert not ok and "agent-a" in why
    assert b.release("gpu-node-1", 3, "agent-a")[0]
    assert a.list() == []


def test_concurrent_acquire_exactly_one_wins(db_path):
    LeaseDB(db_path, NODES).close()  # create schema/WAL before the race
    n = 12
    barrier = threading.Barrier(n)
    results = {}

    def worker(i):
        db = LeaseDB(db_path, NODES)  # own connection per thread
        barrier.wait()
        results[i] = db.acquire("gpu-node-1", 2, f"agent-{i}")[0]
        db.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(results.values()) == 1
    winner = next(i for i, ok in results.items() if ok)
    assert LeaseDB(db_path, NODES).list()[0].holder == f"agent-{winner}"


def test_concurrent_distinct_cards_all_win(db_path):
    LeaseDB(db_path, NODES).close()
    barrier = threading.Barrier(4)
    results = []

    def worker(i):
        db = LeaseDB(db_path, NODES)
        barrier.wait()
        results.append(db.acquire("gpu-node-1", i, f"agent-{i}")[0])
        db.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [True] * 4


@pytest.mark.parametrize("s,sec", [("90", 90), ("90s", 90), ("30m", 1800), ("6h", 21600), ("1.5h", 5400), (600, 600)])
def test_parse_duration(s, sec):
    assert parse_duration(s) == sec


def test_parse_duration_bad():
    with pytest.raises(ValueError):
        parse_duration("six hours")


def test_nodes_from_config():
    cfg = {"hosts": {"gpu_nodes": [{"name": "gpu-node-1", "gpus": 8}, {"name": "gpu-node-2", "gpus": 4}]}}
    assert nodes_from_config(cfg) == {"gpu-node-1": 8, "gpu-node-2": 4}
    assert nodes_from_config({}) == {}
