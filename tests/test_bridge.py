import asyncio

import pytest
from fastapi.testclient import TestClient

from core.bridge import Dedup, Settings, Tagger, create_app
from core.store import MessageStore
from tests.conftest import tg_update


@pytest.fixture
def bridge(fake_tg, tmp_path):
    settings = Settings(token="t", chat_id="111", extra_chat_ids=["-5"], db=tmp_path / "m.db",
                        download_dir=tmp_path / "dl", display_name="Manager")
    app = create_app(settings, tg=fake_tg, store=MessageStore(settings.db), poll=False)
    with TestClient(app) as client:
        yield client, app, fake_tg


def feed(app, *updates):
    for u in updates:
        asyncio.run(app.state.handle_update(u))


def test_tagger_rules():
    t = Tagger("Manager")
    assert t.apply("hello") == "hello"  # no tag registered yet
    t.default = "claude:opus"
    assert t.apply("hello") == "[Manager | claude:opus] hello"
    assert t.apply("[dev — my-project] done") == "[dev — my-project | claude:opus] done"
    t.by_name["dev — my-project"] = "codex:gpt-5"
    assert t.apply("[dev — my-project | stale] done") == "[dev — my-project | codex:gpt-5] done"
    assert t.apply("[System] restarting") == "[System] restarting"


def test_dedup_window():
    d = Dedup(10)
    assert d.get("x", "1") is None
    d.put("x", "1", {"message_id": 5})
    assert d.get("x", "1") == {"message_id": 5}
    assert d.get("x", "2") is None  # different chat is a different message


def test_send_tags_and_stores_as_addressed(bridge):
    client, app, tg = bridge
    client.post("/api/set-tag", json={"tag": "claude:opus"})
    r = client.post("/api/send", json={"message": "hi"}).json()
    assert r["success"]
    assert tg.sent[-1] == ("message", "111", "[Manager | claude:opus] hi")
    assert client.get("/api/messages/pending").json() == []  # bot sends don't wake the loop
    # identical retry inside the window is not re-sent
    client.post("/api/send", json={"message": "hi"})
    assert len(tg.sent) == 1


def test_channel_send_is_not_tagged(bridge):
    client, _, tg = bridge
    client.post("/api/set-tag", json={"tag": "claude:opus"})
    client.post("/api/send", json={"message": "@other_bot ping", "chat_id": "-5"})
    assert tg.sent[-1][2] == "@other_bot ping"


def test_wake_send_queues_for_manager(bridge):
    client, _, _ = bridge
    client.post("/api/send", json={"message": "job finished", "wake": True})
    pending = client.get("/api/messages/pending").json()
    assert [m["content"] for m in pending] == ["job finished"]


def test_poll_queue_and_mark(bridge):
    client, app, _ = bridge
    feed(app, tg_update(1, 10, text="first"), tg_update(2, 11, text="second"),
         tg_update(3, 12, chat_id=999, text="stranger"))
    pending = client.get("/api/messages/pending").json()
    assert [m["content"] for m in pending] == ["first", "second"]
    client.post("/api/messages/mark-addressed", json={"message_ids": [pending[0]["id"]]})
    assert [m["content"] for m in client.get("/api/messages/pending").json()] == ["second"]


def test_reply_context_lookup(bridge):
    client, app, _ = bridge
    feed(app, *[tg_update(i, 100 + i, text=f"m{i}") for i in range(6)])
    feed(app, tg_update(9, 200, text="what about this?", reply_to=102))
    replies = client.get("/api/replies/102").json()
    assert [m["content"] for m in replies] == ["what about this?"]
    around = client.get("/api/messages/around/102", params={"window": 1}).json()
    assert [m["content"] for m in around] == ["m1", "m2", "m3"]


def test_file_download_recorded(bridge):
    client, app, _ = bridge
    feed(app, tg_update(1, 50, text="", document={"file_id": "abc", "file_name": "notes.pdf", "file_size": 3}))
    rows = client.get("/api/downloads").json()
    assert rows[0]["file_name"] == "notes.pdf" and rows[0]["file_path"].endswith("notes.pdf")


def test_send_file_missing(bridge):
    client, _, _ = bridge
    assert client.post("/api/send_file", json={"file_path": "/nonexistent.png"}).json()["success"] is False
