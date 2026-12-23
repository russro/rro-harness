"""The bridge on a ChatApp, and Slack with a stand-in for its client. No network."""
import asyncio
import time

import pytest
from slack_sdk.errors import SlackApiError

from chat.base import TOO_OLD, Button, ChatError, Click, Message, Place, Ref
from chat.memory import MemoryChat
from chat.slack_app import SlackChat
from core.bridge import Settings, connect, create_app
from core.chat_api import ChatAppAPI

ROOM = Place("10")


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 10))


# --- the bridge ---
@pytest.fixture
def bridge(tmp_path):
    chat = MemoryChat({"10": {"7"}})
    api = ChatAppAPI(chat, wait=1)
    app = create_app(Settings(token="x", chat_id="10", db=tmp_path / "m.db", download_dir=tmp_path / "dl"), tg=api, poll=False)
    route = {r.path: r.endpoint for r in app.routes}
    return chat, api, app, route


def test_a_message_a_file_and_a_click_reach_the_queue(bridge, tmp_path):
    chat, api, app, route = bridge
    (tmp_path / "a.txt").write_text("data"); (tmp_path / "b.txt").write_text("more")

    async def go():
        await api.get_me()
        ref = await chat.write(ROOM, "7", "hello")
        await chat.write(ROOM, "8", "I am not listed")
        while api.inbox.empty():
            await asyncio.sleep(0.01)
        await api.hear(Message(Ref(ROOM, "50"), "7", "Ada", "two files", files=[tmp_path / "a.txt", tmp_path / "b.txt"], reply_to=ref.id))
        await api.hear(Click(Ref(ROOM, "50"), "7", "Ada", "yes"))
        await api.hear(Click(Ref(ROOM, "50"), "7", "Ada", "yes"))
        for _ in range(4):
            for u in await api.get_updates(None):
                await app.state.handle_update(u)
        assert await api.get_updates(None) == []
        await api.close()
    run(go())
    rows = app.state.store.pending()
    assert [r["content"] for r in rows][:1] == ["hello"] and len(rows) == 4
    assert rows[1]["file_name"] == "a.txt" and "b.txt" in rows[1]["content"] and rows[1]["reply_to_message_id"] == 1
    assert rows[2]["content"] == '[clicked "yes"]' and rows[2]["message_id"] != rows[3]["message_id"]


def test_sending_editing_and_deleting(bridge):
    chat, api, app, route = bridge
    from core.bridge import DeleteRequest, EditRequest, SendRequest

    async def go():
        sent = await route["/api/send"](SendRequest(message="word " * 50))
        assert sent["success"] and len(sent["message_ids"]) == 3  # cut to this app's length, and every piece is known
        first = sent["message_ids"][0]
        assert (await route["/api/edit"](EditRequest(chat_id="10", message_id=first, text="new")))["success"]
        assert (await route["/api/delete"](DeleteRequest(chat_id="10", message_id=first)))["success"]
        assert not (await route["/api/edit"](EditRequest(chat_id="10", message_id=first, text="gone")))["success"]
    run(go())
    assert not app.state.store.pending()  # the agent's own messages don't wake it


def test_discord_needs_a_list_of_people(monkeypatch, tmp_path):
    from core import config
    monkeypatch.setattr(config, "load_dotenv", lambda *a: None)
    monkeypatch.setattr(config, "load", lambda *a: {"chat": {"app": "discord"}, "bridge": {"db": str(tmp_path / "d"), "download_dir": str(tmp_path)}})
    for k, v in {"DISCORD_TOKEN": "t", "DISCORD_CHANNEL_ID": "10", "BRIDGE_TOKEN": "b", "DISCORD_USER_IDS": ""}.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit, match="DISCORD_USER_IDS"):
        Settings.from_config()
    monkeypatch.setenv("DISCORD_USER_IDS", "7, 8")
    api = connect(Settings.from_config())
    assert api.app.people == {"10": {"7", "8"}} and api.max_len == 2000


# --- Slack ---
class FakeSlack:
    def __init__(self):
        self.calls, self.error = [], None

    def __getattr__(self, method):
        async def call(**args):
            self.calls.append((method, args))
            if self.error:
                raise SlackApiError("no", {"error": self.error})
            return {"ts": f"1700000000.{len(self.calls):06}", "user": {"real_name": "Ada"}, "file": {"id": "F1"}}
        return call


@pytest.fixture
def slack(tmp_path):
    chat = SlackChat("xoxb", "xapp", {"C1": {"U7"}}, tmp_path, client=FakeSlack())
    chat.got = []

    async def handler(e):
        chat.got.append(e)
    chat.handler = handler
    return chat


def test_slack_hears_only_who_is_listed(slack):
    ev = {"channel": "C1", "user": "U7", "ts": "1.1", "text": "hi"}

    async def go():
        for e in (ev, {**ev, "user": "U8"}, {**ev, "channel": "C2"}, {**ev, "bot_id": "B"}, {**ev, "subtype": "message_changed"},
                  {**ev, "ts": "1.2", "thread_ts": "1.1"}, {**ev, "ts": "1.3", "thread_ts": "1.3"}, ev):  # the last one again
            await slack.on_message(e)
    run(go())
    assert [m.ref for m in slack.got] == [Ref(Place("C1"), "1.1"), Ref(Place("C1", "1.1"), "1.2"), Ref(Place("C1"), "1.3")]
    assert slack.got[0].sender_name == "Ada"


def test_slack_clicks_are_answered_first_and_checked(slack):
    order = []

    async def ack():
        order.append("ack")
    now = f"{time.time():.6f}"
    body = {"message": {"ts": now}, "channel": {"id": "C1"}, "user": {"id": "U7", "username": "ada"}, "actions": [{"value": "yes"}]}
    run(slack.on_click(ack, body))
    run(slack.on_click(ack, {**body, "user": {"id": "U8"}}))
    assert order == ["ack", "ack"] and [c.value for c in slack.got] == ["yes"]
    assert slack.client.calls[-1][0] == "chat_postEphemeral"
    old = {**body, "message": {"ts": f"{time.time() - 49 * 3600:.6f}"}}
    run(slack.on_click(ack, old))
    assert len(slack.got) == 1 and slack.client.calls[-1][1]["text"] == TOO_OLD
    run(slack.on_click(ack, {**old, "actions": [{"value": "stop"}]}))
    assert slack.got[-1].value == "stop"


def test_slack_buttons_threads_and_errors(slack, tmp_path):
    async def go():
        place = await slack.open_thread(Ref(Place("C1"), "1.1"), "steps")
        ref = (await slack.send(place, "Go on?", [Button("Yes", "yes"), Button("No", "no")]))[0]
        assert ref.place == Place("C1", "1.1")
        sent = slack.client.calls[-1][1]
        assert sent["thread_ts"] == "1.1" and [b["value"] for b in sent["blocks"][1]["elements"]] == ["yes", "no"]
        await slack.edit(ref, "Done")
        assert slack.client.calls[-1][1]["blocks"] == [{"type": "markdown", "text": "Done"}]  # the buttons are gone
        await slack.react(ref, "✅")
        assert slack.client.calls[-1][1]["name"] == "white_check_mark"
        slack.client.error = "message_not_found"
        await slack.delete(ref)
        await slack.react(ref, "✅")
        with pytest.raises(ChatError, match="message_not_found"):
            await slack.edit(ref, "x")
        with pytest.raises(ChatError, match="not found"):
            await slack.send_file(place, tmp_path / "none")
    run(go())
