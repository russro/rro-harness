"""Slack: what was missed, edits and deletions, Markdown, limits. With a stand-in for Slack that behaves as its documentation says."""
import asyncio
import time

import pytest

from chat.base import Button, ChatError, Deleted, Edited, Place, Ref, Unreachable
from engine.store import Store

slack_app = pytest.importorskip("chat.slack_app")
SlackChat, SlackApiError = slack_app.SlackChat, slack_app.SlackApiError
C1 = Place("C1")
T0 = float(int(time.time()) - 5000)


def ts(n):
    return f"{T0 + n:.6f}"


class Reply(dict):
    status_code, headers = 200, {"Retry-After": "0.01"}


class Workspace:
    """Keeps messages and gives them out in pages, newest first for a channel and oldest first for a thread. Answers are only in their thread."""

    def __init__(self, page=2):
        self.messages, self.calls, self.errors, self.page = {}, [], [], page

    def write(self, n, text, thread=None, user="U7", **more):
        self.messages[ts(n)] = {"ts": ts(n), "user": user, "text": text, **({"thread_ts": thread} if thread else {}), **more}
        return self.messages[ts(n)]

    def __getattr__(self, method):
        async def call(**a):
            self.calls.append((method, a))
            if self.errors:
                raise SlackApiError("no", Reply(error=self.errors.pop(0)))
            if method in ("conversations_history", "conversations_replies"):
                found = [m for m in self.messages.values() if float(m["ts"]) >= float(a.get("oldest") or 0)]
                if method == "conversations_history":
                    found = sorted((m for m in found if m.get("thread_ts") in (None, m["ts"])), key=lambda m: m["ts"], reverse=True)
                else:
                    found = sorted((m for m in found if a["ts"] in (m["ts"], m.get("thread_ts"))), key=lambda m: m["ts"])
                at, size = int(a.get("cursor") or 0), min(self.page, a["limit"])
                more = str(at + size) if at + size < len(found) else ""
                return {"messages": found[at:at + size], "response_metadata": {"next_cursor": more}}
            return {"ts": "9.9", "user": {"real_name": "Ada"}, "channel": {"id": "D1"}}
        return call


@pytest.fixture
def bed(tmp_path):
    chat = SlackChat("xoxb", "xapp", {"C1": {"U7"}}, tmp_path, client=Workspace())
    chat.changes, chat.bookmarks, chat.got = True, Store(tmp_path / "e.db"), []

    async def handler(e):
        chat.got.append(e)
        if hasattr(e, "sender_id"):
            chat.bookmarks.add(e, "C1")
    chat.handler = handler
    return chat, chat.client, chat.bookmarks


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 10))


def test_what_was_missed_comes_once_in_order_and_nothing_from_before_the_first_start(bed):
    chat, slack, store = bed
    slack.write(1, "long ago")
    run(chat.catch_up())
    assert chat.got == [] and store.last("C1") == ts(1)
    root = slack.write(2, "one &amp; &lt;two&gt; <https://a.example/x|here>")
    for n in range(3, 8):
        slack.write(n, f"m{n}")
    slack.write(8, "from the bot", bot_id="B1")
    slack.write(9, "a stranger", user="U9")
    slack.write(10, "in the thread", thread=root["ts"])
    root["latest_reply"] = ts(10)
    run(chat.on_message({"channel": "C1", **slack.messages[ts(5)]}))  # this one arrived by itself
    run(chat.catch_up())
    run(chat.catch_up())
    assert [m.text for m in chat.got] == ["m5", "one & <two> https://a.example/x", "m3", "m4", "m6", "m7", "in the thread"]
    assert [m.late for m in chat.got] == [False] + [True] * 6
    assert chat.got[-1].ref.place == Place("C1", ts(2)) and store.last("C1") == ts(9)
    assert max(a["limit"] for m, a in slack.calls if m == "conversations_history") <= 999


def test_a_known_thread_is_looked_into_even_if_it_began_long_ago(bed):
    chat, slack, store = bed
    slack.write(-90000, "the root")
    slack.write(1, "x", thread=ts(-90000))
    slack.write(2, "newest")
    run(chat.on_message({"channel": "C1", **slack.messages[ts(1)]}))
    run(chat.catch_up())
    slack.write(20, "missed", thread=ts(-90000))
    run(chat.catch_up())
    assert [m.text for m in chat.got] == ["x", "missed"]


def test_edits_and_deletions_that_were_missed(bed):
    chat, slack, store = bed
    slack.write(0, "start")
    run(chat.catch_up())
    for n in (1, 2, 3):
        slack.write(n, f"m{n}")
        run(chat.on_message({"channel": "C1", **slack.messages[ts(n)]}))
    chat.got.clear()
    slack.messages[ts(1)].update(text="better", edited={"ts": ts(4)})
    del slack.messages[ts(2)]
    slack.messages[ts(3)]["subtype"] = "tombstone"
    run(chat.catch_up())
    assert chat.got == [Edited(Ref(C1, ts(1)), "better"), Deleted(Ref(C1, ts(2))), Deleted(Ref(C1, ts(3)))]


def test_a_failure_in_between_loses_nothing(bed):
    chat, slack, store = bed
    slack.write(0, "start")
    run(chat.catch_up())
    slack.write(1, "missed")
    slack.errors = ["internal_error"]
    run(chat.catch_up())
    assert chat.got == [] and store.last("C1") == ts(0)

    async def broken(e):
        raise RuntimeError("disk full")
    good, chat.handler = chat.handler, broken
    run(chat.catch_up())
    chat.handler = good
    run(chat.catch_up())
    assert [m.text for m in chat.got] == ["missed"]


def test_events_of_changes(bed):
    chat, _, _ = bed
    old = {"ts": ts(1), "user": "U7", "text": "a"}

    async def go():
        async def change(new, **more):
            await chat.on_message({"channel": "C1", "subtype": "message_changed", "ts": ts(9), "message": new, "previous_message": old, **more})
        await change({**old, "text": "b", "edited": {"ts": ts(9)}})
        await change({**old, "attachments": [{}]})                                  # a link preview
        await change({**old, "text": "b", "user": "U9", "edited": {"ts": ts(9)}})   # not on the list
        await change({**old, "subtype": "tombstone"})
        await chat.on_message({"channel": "C1", "subtype": "message_deleted", "ts": ts(9), "deleted_ts": ts(2), "previous_message": {"thread_ts": ts(1)}})
        chat.changes = False  # a handler that doesn't know of changes gets none
        await change({**old, "text": "b", "edited": {"ts": ts(9)}})
        await chat.on_message({"channel": "C1", "subtype": "message_deleted", "ts": ts(9), "deleted_ts": ts(2)})
    run(go())
    assert chat.got == [Edited(Ref(C1, ts(1)), "b"), Deleted(Ref(C1, ts(1))), Deleted(Ref(Place("C1", ts(1)), ts(2)))]


def test_a_new_connection_starts_a_look(bed):
    chat, slack, _ = bed

    async def go():
        looking = asyncio.create_task(chat._keep_looking())
        await chat._on_socket(None, {"type": "events_api"})
        await asyncio.sleep(0.02)
        assert not slack.calls
        await chat._on_socket(None, {"type": "hello"})
        await asyncio.sleep(0.02)
        looking.cancel()
        assert slack.calls[0][0] == "conversations_history"
    run(go())


def test_markdown_and_the_older_way_if_slack_refuses_it(bed):
    chat, slack, _ = bed

    async def go():
        await chat.send(C1, "**bold** <!channel>", [Button("Yes", "0")])
        sent = slack.calls[-1][1]
        assert [b["type"] for b in sent["blocks"]] == ["markdown", "actions"] and "<!channel>" not in str(sent)
        assert sent["unfurl_links"] is False
        slack.errors = ["invalid_blocks"]
        await chat.send(C1, "x" * 7000)
        assert [b["type"] for b in slack.calls[-1][1]["blocks"]] == ["section"] * 3
        slack.errors = ["channel_not_found"]
        with pytest.raises(ChatError):
            await chat.send(C1, "x")
        code = "intro\n```python\n" + "print('x')\n" * 2000 + "```\nend"
        before = len(slack.calls)
        await chat.send(C1, code)
        pieces = [a["blocks"][0]["text"] for _, a in slack.calls[before:]]
        assert len(pieces) == 2 and all(len(p) <= chat.max_len and p.count("```") == 2 for p in pieces) and pieces[1].startswith("```python\n")
    run(go())


def test_too_fast_means_wait_but_a_clock_can_skip_a_tick(bed):
    chat, slack, _ = bed

    async def go():
        slack.errors = ["ratelimited", "ratelimited"]
        await chat.send(C1, "x")
        assert len(slack.calls) == 3
        slack.errors = ["ratelimited"]
        with pytest.raises(Unreachable):
            await chat.edit(Ref(C1, "1.1"), "Working")
        slack.errors = ["ratelimited"] * 3
        with pytest.raises(Unreachable):  # not for ever: the engine tries later
            await chat.send(C1, "x")
    run(go())


def test_the_token_goes_only_to_slack(bed, monkeypatch):
    chat, _, _ = bed

    def no(*a, **k):
        raise AssertionError("asked")
    monkeypatch.setattr(slack_app.httpx, "AsyncClient", no)
    for url in ("https://slack.com.evil.example/x", "http://files.slack.com/x", "https://evilslack.com/x", None):
        assert run(chat._save("1.1", {"id": "F1", "url_private_download": url})) is None
    assert run(chat._save("1.1", {"id": "F1", "url_private_download": "https://files.slack.com/x", "size": 10 ** 9})) is None


def test_a_private_message_opens_the_conversation_with_this_person(bed):
    chat, slack, _ = bed

    async def go():
        assert await chat.private("U7") == Place("D1")
        assert slack.calls[-1] == ("conversations_open", {"users": "U7"})
    run(go())


def test_the_cancel_button_is_found_again_by_its_click(bed):
    """The place in a click must be the one under which the button was sent, in the channel and in a thread. It never expires."""
    chat, slack, _ = bed

    async def go():
        async def ack():
            pass
        for thread in (None, "5.5"):
            sent = (await chat.send(Place("C1", thread), "In the queue", [Button("Cancel", "cancel")]))[-1]
            await chat.on_click(ack, {"message": {"ts": sent.id, **({"thread_ts": thread} if thread else {})}, "channel": {"id": "C1"},
                                     "user": {"id": "U7"}, "actions": [{"value": "cancel"}]})
            assert chat.got[-1].on == sent and chat.got[-1].value == "cancel"
    run(go())
