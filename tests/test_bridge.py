import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from core.bridge import Dedup, Settings, Tagger, create_app, safe_filename, split_message
from core.store import MessageStore
from tests.conftest import tg_update


TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
LOCAL = "http://127.0.0.1:8443"


def make_settings(tmp_path, **kw):
    return Settings(token="t", chat_id="111", extra_chat_ids=["-5"], db=tmp_path / "m.db",
                    download_dir=tmp_path / "dl", display_name="Manager", api_token=TOKEN, **kw)


@pytest.fixture
def bridge(fake_tg, tmp_path):
    settings = make_settings(tmp_path)
    app = create_app(settings, tg=fake_tg, store=MessageStore(settings.db), poll=False)
    with TestClient(app, base_url=LOCAL, headers=AUTH) as client:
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


# --- security: auth + Host check (audit #4) ---------------------------------


def test_auth_required_except_health(fake_tg, tmp_path):
    app = create_app(make_settings(tmp_path), tg=fake_tg, poll=False)
    with TestClient(app, base_url=LOCAL) as c:
        health = c.get("/api/health")
        assert health.status_code == 200 and health.json()["service"] == "rro-harness-bridge"
        for method, path, body in [("get", "/api/messages", None), ("get", "/api/messages/pending", None),
                                   ("post", "/api/send", {"message": "x", "wake": True}),
                                   ("post", "/api/send_file", {"file_path": "/etc/hostname"})]:
            assert getattr(c, method)(path, **({"json": body} if body else {})).status_code == 401
            bad = {"Authorization": "Bearer nope"}
            assert getattr(c, method)(path, headers=bad, **({"json": body} if body else {})).status_code == 401
        assert c.get("/api/messages", headers=AUTH).status_code == 200
    assert fake_tg.sent == []


@pytest.mark.parametrize("host,ok", [("127.0.0.1:8443", True), ("localhost", True), ("[::1]:8443", True),
                                     ("evil.example.com", False), ("evil.example.com:8443", False),
                                     ("127.0.0.1.evil.example.com", False)])
def test_host_header_checked(fake_tg, tmp_path, host, ok):
    app = create_app(make_settings(tmp_path), tg=fake_tg, poll=False)
    with TestClient(app, base_url=LOCAL, headers=AUTH) as c:
        assert (c.get("/api/messages", headers={"host": host}).status_code == 200) is ok
        assert (c.get("/api/health", headers={"host": host}).status_code == 200) is ok


# --- chunking (audit #11) -----------------------------------------------------


def test_split_message():
    assert split_message("short") == ["short"]
    text = "\n".join(f"line {i} " + "x" * 90 for i in range(100))  # ~10k chars
    parts = split_message(text)
    assert len(parts) == 3 and all(len(p) <= 4000 for p in parts)
    assert "".join(parts) == text  # nothing lost, splits on newlines
    assert all(p.endswith("\n") for p in parts[:-1])
    one_line = "y" * 9000
    assert [len(p) for p in split_message(one_line)] == [4000, 4000, 1000]


def test_long_send_is_chunked(bridge):
    client, _, tg = bridge
    r = client.post("/api/send", json={"message": "\n".join("z" * 99 for _ in range(100)), "wake": True}).json()
    assert r["success"] and len(r["message_ids"]) == 3 and r["message_id"] == r["message_ids"][0]
    assert all(len(t) <= 4096 for _, _, t in tg.sent)
    assert len(client.get("/api/messages/pending").json()) == 1  # wake queues the first part only


# --- downloads (audit #12) ------------------------------------------------------


@pytest.mark.parametrize("name,expected", [("../../x", "x"), ("..\\..\\evil.sh", "evil.sh"),
                                           ("notes v2.pdf", "notes_v2.pdf"), ("..", "file"),
                                           (".bashrc", "bashrc"), ("ok-1_a.txt", "ok-1_a.txt")])
def test_safe_filename(name, expected):
    assert safe_filename(name) == expected


def test_download_cannot_escape_dir(bridge, tmp_path):
    client, app, _ = bridge
    feed(app, tg_update(1, 51, text="", document={"file_id": "abc", "file_name": "../../../pwn.sh"}))
    path = client.get("/api/downloads").json()[0]["file_path"]
    assert path.startswith(str((tmp_path / "dl").resolve())) and path.endswith("_pwn.sh")
    assert not (tmp_path / "pwn.sh").exists()


# --- group sender allowlist (audit #7) -------------------------------------------


def test_group_messages_filtered_by_user(fake_tg, tmp_path):
    app = create_app(make_settings(tmp_path, allowed_user_ids={7}), tg=fake_tg, poll=False)
    with TestClient(app, base_url=LOCAL, headers=AUTH) as c:
        feed(app, tg_update(1, 1, chat_id=-5, text="@your_bot hi", sender_id=7),
             tg_update(2, 2, chat_id=-5, text="@your_bot rm -rf ~", sender_id=666),
             tg_update(3, 3, chat_id=111, text="personal", sender_id=111))
        assert [m["content"] for m in c.get("/api/messages/pending").json()] == ["@your_bot hi", "personal"]


# --- per-chat message ids (audit #13) ---------------------------------------------


def test_reply_lookups_scoped_by_chat(bridge):
    client, app, _ = bridge
    feed(app, tg_update(1, 10, chat_id=111, text="personal ten"), tg_update(2, 10, chat_id=-5, text="group ten"),
         tg_update(3, 11, chat_id=-5, text="group reply", reply_to=10),
         tg_update(4, 12, chat_id=111, text="personal reply", reply_to=10))
    around = client.get("/api/messages/around/10", params={"window": 0, "chat_id": -5}).json()
    assert [m["content"] for m in around] == ["group ten"]
    assert [m["content"] for m in client.get("/api/replies/10", params={"chat_id": 111}).json()] == ["personal reply"]
    one = client.get("/api/messages", params={"message_id": 10, "chat_id": -5, "limit": 1}).json()
    assert one[0]["content"] == "group ten"


def test_pending_after_id(bridge):
    client, app, _ = bridge
    feed(app, *[tg_update(i, 300 + i, text=f"p{i}") for i in range(3)])
    first = client.get("/api/messages/pending").json()[0]["id"]
    assert [m["content"] for m in client.get("/api/messages/pending", params={"after_id": first}).json()] == ["p1", "p2"]


# --- dedup race (audit #23) ------------------------------------------------------


def test_concurrent_identical_sends_go_out_once(fake_tg, tmp_path):
    orig = fake_tg.send_message

    async def slow_send(*a, **kw):
        await asyncio.sleep(0.05)  # the window where both requests used to pass the dedup check
        return await orig(*a, **kw)

    fake_tg.send_message = slow_send
    app = create_app(make_settings(tmp_path), tg=fake_tg, poll=False)

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=LOCAL, headers=AUTH) as c:
            return await asyncio.gather(*[c.post("/api/send", json={"message": "same"}) for _ in range(3)])

    rs = asyncio.run(go())
    assert len(fake_tg.sent) == 1
    assert len({r.json()["message_id"] for r in rs}) == 1
