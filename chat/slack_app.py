"""Slack, through Socket Mode (an outgoing connection: no public address needed).

NOT YET RUN AGAINST A REAL WORKSPACE: written from Slack's documentation and tested with a stand-in.

Setup at https://api.slack.com/apps: switch on Socket Mode (gives the app token, xapp-..., scope connections:write),
switch on Interactivity and the events message.channels and message.groups, install the app (gives the bot token, xoxb-...),
and invite it to the channel. Bot scopes: chat:write, channels:history, groups:history, files:read, files:write,
reactions:write, users:read. Needs the extra: uv sync --extra slack
For direct messages also the scope im:write (the bot writes to one person), and to hear them the event message.im with im:history, "Allow users
to send messages" under App Home, and the DM's ID (D...) among the channels. After a new scope the app has to be installed again.

Slack calls its events "best-effort", and none arrive while this computer sleeps. With `bookmarks` set (engine/ does it), every new
connection and every CATCH_UP seconds the channels' history is read from the last known message on: what was missed arrives as a Message
with late=True, and with `changes` also what was edited or deleted meanwhile. This needs an app that is internal to its workspace: others
may read the history only once a minute. Not seen: an answer in a thread that is older than the gap and that the bot doesn't know.

Different from Discord: a message is known by its time ("ts") and only together with its channel; there is no reply
link, only threads; a bot can edit and delete only its own messages.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
import httpx
from loguru import logger
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp
from slack_sdk.errors import SlackApiError

from chat.base import TOO_OLD, ChatApp, ChatError, Click, Deleted, Edited, Message, Place, Ref, Unreachable

EMOJI = {"👀": "eyes", "✅": "white_check_mark", "⚠️": "warning", "❌": "x"}  # Slack wants names
GONE = {"service_unavailable", "internal_error", "fatal_error", "request_timeout", "ratelimited"}  # Slack's trouble, not the message's
BAD_BLOCKS = {"invalid_blocks", "invalid_blocks_format", "block_mismatch"}
WRITTEN = (None, "file_share", "thread_broadcast")  # not "X joined"


def plain(text: str) -> str:
    """As the person wrote it: Slack puts links in <...> and writes & < > as in HTML."""
    text = re.sub(r"<((?:https?|mailto):[^|>]+)(?:\|[^>]*)?>", r"\1", text or "")
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


class SlackChat(ChatApp):
    name = "slack"
    max_len = 11500      # Slack takes 12,000 characters of Markdown per message
    edit_gap = 1.5       # chat.update: about 50 a minute, for all channels together
    catches_up = True
    CATCH_UP = 600       # seconds between two looks at the history while the connection stands
    LOOK_BACK = 3600     # seconds before the last known message in which edits and deletions are still noticed
    MAX_FILE = 100 * 1024 ** 2

    def __init__(self, bot_token: str, app_token: str, people: dict[str, set[str]], downloads: Path, client=None):
        super().__init__(people)
        self.bot_token, self.app_token, self.downloads = bot_token, app_token, Path(downloads)
        self.client, self.handler, self.socket = client, None, None
        self.names: dict[str, str] = {}
        self._seen: OrderedDict[Ref, None] = OrderedDict()  # Slack sends an event again if it isn't sure that it arrived
        self._order: dict[str, asyncio.Lock] = {}           # per channel: an edit must not overtake its message
        self._look = asyncio.Event()                        # time to read the history

    # --- connection ---
    async def run(self, handler):
        self.handler = handler
        app = AsyncApp(token=self.bot_token)
        self.client = app.client
        app.event("message")(self.on_message)
        app.action({"type": "button"})(self.on_click)
        self.socket = AsyncSocketModeHandler(app, self.app_token)
        self.socket.client.message_listeners.append(self._on_socket)
        looking = asyncio.create_task(self._keep_looking())
        try:
            await self.socket.start_async()  # reconnects by itself
        finally:
            looking.cancel()

    async def close(self):
        if self.socket:
            await self.socket.close_async()

    # --- incoming ---
    @staticmethod
    def place_of(channel: str, msg: dict) -> Place:
        thread = msg.get("thread_ts")
        return Place(channel, thread if thread != msg.get("ts") else None)  # the first message of a thread stands in the channel

    async def on_message(self, event):
        """Everything that happens to messages comes here: new ones, edits, deletions."""
        channel, kind = event["channel"], event.get("subtype")
        async with self._order.setdefault(channel, asyncio.Lock()):
            if kind == "message_changed":
                await self._changed(channel, event.get("message") or {}, event.get("previous_message") or {})
            elif kind == "message_deleted":
                await self._deleted(channel, {**(event.get("previous_message") or {}), "ts": event["deleted_ts"]})
            else:
                await self._new(channel, event)

    def _from_a_person(self, channel: str, msg: dict) -> bool:
        return msg.get("subtype") in WRITTEN and not msg.get("bot_id") and self.allows(Place(channel), msg.get("user", ""))

    async def _new(self, channel, msg, late=False):
        if not self._from_a_person(channel, msg):
            return
        ref, user = Ref(self.place_of(channel, msg), msg["ts"]), msg["user"]
        if ref in self._seen or (self.bookmarks and self.bookmarks.knows(channel, ref.id)):
            return
        self._seen[ref] = None
        while len(self._seen) > 2000:
            self._seen.popitem(last=False)
        try:
            # Bolt has already told Slack that the event arrived, so a large file may take its time
            files = [f for f in [await self._save(msg["ts"], f) for f in msg.get("files", [])] if f]
            await self.handler(Message(ref, user, await self._name(user), plain(msg.get("text")), files=files, sent=float(msg["ts"]), late=late))
        except BaseException:
            self._seen.pop(ref, None)  # not handled: it may come again
            raise

    async def _changed(self, channel, new, old):
        if new.get("subtype") == "tombstone":  # deleted, but there are answers in its thread
            await self._deleted(channel, new)
        elif self.changes and new.get("edited") and new.get("text") != old.get("text") and self._from_a_person(channel, new):
            await self.handler(Edited(Ref(self.place_of(channel, new), new["ts"]), plain(new.get("text"))))  # without "edited": only a link preview

    async def _deleted(self, channel, msg):
        if self.changes and channel in self.people:
            await self.handler(Deleted(Ref(self.place_of(channel, msg), msg["ts"])))

    # --- what was missed ---
    async def _on_socket(self, client, message, raw=None):
        if message.get("type") == "hello":  # the first thing on every new connection
            self._look.set()

    async def _keep_looking(self):
        while True:
            try:
                await asyncio.wait_for(self._look.wait(), self.CATCH_UP)
            except asyncio.TimeoutError:
                pass
            self._look.clear()
            await self.catch_up()

    async def catch_up(self) -> None:
        """Read the history of every channel since the last look. A channel that fails is tried again next time, from the same place."""
        if not self.bookmarks:
            return
        for channel in list(self.people):
            try:
                await self._catch_up(channel)
            except Exception as e:
                logger.warning(f"[slack] could not read what was missed in {channel}: {type(e).__name__}: {e}")

    async def _catch_up(self, channel):
        last = self.bookmarks.last(channel)
        if last is None:  # the very first start: what was written before the bot was there is not for it
            newest = (await self._call("conversations_history", channel=channel, limit=1))["messages"]
            self.bookmarks.mark(channel, newest[0]["ts"] if newest else f"{time.time():.6f}")
            return
        waiting = self.bookmarks.waiting(channel)
        oldest = f"{min([float(last) - self.LOOK_BACK, *(float(r.id) for r in waiting)]):.6f}"
        found = await self._pages("conversations_history", channel=channel, oldest=oldest)
        newest = max([last, *(m["ts"] for m in found)], key=float)
        threads = {*self.bookmarks.threads(channel), *(r.place.thread for r in waiting if r.place.thread),
                   *(m["ts"] for m in found if float(m.get("latest_reply") or 0) > float(oldest))}
        read = {None}  # the threads that could be read; None is the channel itself
        for thread in sorted(threads):
            try:
                found += await self._pages("conversations_replies", channel=channel, ts=thread, oldest=oldest)
                read.add(thread)
            except Unreachable:
                raise
            except ChatError:
                if any(r.place.thread == thread for r in waiting):
                    logger.info(f"[slack] thread {thread} in {channel} can't be read")
        there = {m["ts"]: m for m in found if m.get("subtype") != "tombstone"}
        async with self._order.setdefault(channel, asyncio.Lock()):
            for ts in sorted(there, key=float):
                m = there[ts]
                if float(ts) > float(last):
                    await self._new(channel, m, late=True)
                if m.get("edited") and self.bookmarks.knows(channel, ts):
                    await self._changed(channel, m, {})  # whoever stores the messages sees whether the text is new
            for ref in waiting:
                if ref.id not in there and ref.place.thread in read:
                    await self._deleted(channel, {"ts": ref.id, "thread_ts": ref.place.thread})
        self.bookmarks.mark(channel, newest)  # last: after a crash in between it begins here again

    async def _pages(self, method, **args) -> list[dict]:
        out, cursor = [], None
        while True:
            r = await self._call(method, limit=200, inclusive=True, **args, **({"cursor": cursor} if cursor else {}))
            out += r["messages"]
            cursor = (r.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                return out

    async def _name(self, user: str) -> str:
        if user not in self.names:
            try:
                u = (await self.client.users_info(user=user))["user"]
                self.names[user] = u.get("profile", {}).get("display_name") or u.get("real_name") or user
            except SlackApiError:
                return user
        return self.names[user]

    async def _save(self, ts: str, f: dict) -> Path | None:
        url = f.get("url_private_download")
        at = urlparse(url or "")
        if at.scheme != "https" or not f".{at.hostname}".endswith(".slack.com") or (f.get("size") or 0) > self.MAX_FILE:
            return None  # the bot's token goes to Slack and nowhere else
        async with httpx.AsyncClient(follow_redirects=False) as http:  # a redirect would mean the login page
            r = await http.get(url, headers={"Authorization": f"Bearer {self.bot_token}"}, timeout=120)
        if r.status_code != 200:
            return None  # usually the scope files:read is missing
        self.downloads.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = Path((f.get("name") or "file").replace("\\", "/")).name.lstrip(".") or "file"  # the sender chose it
        dest = self.downloads / f"{ts}_{f['id']}_{name}"
        await asyncio.to_thread(dest.write_bytes, r.content)
        return dest

    async def on_click(self, ack, body):
        await ack()  # first: Slack shows an error after 3 seconds
        msg, channel, user = body["message"], body["channel"]["id"], body["user"]
        place = self.place_of(channel, msg)
        if not self.allows(place, user["id"]):
            await self.client.chat_postEphemeral(channel=channel, user=user["id"], text="These buttons are not for you.")
            return
        if self.expired(float(msg["ts"]), body["actions"][0]["value"]):
            await self.client.chat_postEphemeral(channel=channel, user=user["id"], text=TOO_OLD)
            return
        await self.handler(Click(Ref(place, msg["ts"]), user["id"], user.get("username") or user["id"], body["actions"][0]["value"]))

    # --- outgoing ---
    async def _call(self, method: str, **args):
        if self.client is None:
            raise Unreachable("not connected to Slack yet")
        try:
            for last in (False, False, True):
                try:
                    return await getattr(self.client, method)(**args)
                except SlackApiError as e:
                    if last or e.response["error"] != "ratelimited" or method in ("chat_update", "reactions_add"):  # those can be left out
                        raise
                    headers = getattr(e.response, "headers", None) or {}
                    await asyncio.sleep(min(float(headers.get("Retry-After") or headers.get("retry-after") or 5), 60))
        except SlackApiError as e:
            why = e.response["error"]
            gone = why in GONE or (getattr(e.response, "status_code", None) or 0) >= 500
            raise (Unreachable if gone else ChatError)(f"Slack refused {method}: {why}") from e
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            raise Unreachable(f"Slack does not respond to {method}: {e or type(e).__name__}") from e

    @staticmethod
    def _blocks(text, buttons, simple=False):
        """The "markdown" block shows what models write. simple: Slack's older block, if it refuses the new one."""
        if simple:
            body = [{"type": "section", "text": {"type": "mrkdwn", "text": text[i:i + 3000]}} for i in range(0, len(text), 3000)]
        else:
            body = [{"type": "markdown", "text": text}]
        return (body if text.strip() else []) + ([{"type": "actions", "elements": [
            {"type": "button", "text": {"type": "plain_text", "text": b.text[:75]}, "value": b.value[:2000], "action_id": f"button-{i}"}
            for i, b in enumerate(buttons)]}] if buttons else [])

    async def _show(self, method, text, buttons, **args):
        text = text.replace("<!", "<\u200b!")  # <!channel> would call everybody
        for simple in (False, True):
            try:
                # "text" is for notifications and screen readers
                return await self._call(method, text=text[:3000] or " ", blocks=self._blocks(text, buttons, simple), **args)
            except ChatError as e:
                why = str(e).rsplit(": ", 1)[-1]
                if simple or why not in BAD_BLOCKS:
                    raise
                logger.warning(f"[slack] {why} for a Markdown block; sending it the older way")

    async def _send(self, place, text, buttons, reply_to):
        # no previews: Slack would open every link the agent writes, and a link can carry data out
        r = await self._show("chat_postMessage", text, buttons, channel=place.channel, thread_ts=place.thread, unfurl_links=False, unfurl_media=False)
        return Ref(place, r["ts"])

    async def edit(self, ref, text, buttons=()):
        await self._show("chat_update", text[:self.max_len], buttons, channel=ref.place.channel, ts=ref.id)

    async def delete(self, ref):
        try:
            await self._call("chat_delete", channel=ref.place.channel, ts=ref.id)
        except ChatError as e:
            if "message_not_found" not in str(e):  # already gone
                raise

    async def send_file(self, place, path, caption=""):
        path = Path(path)
        if not path.is_file():
            raise ChatError(f"file not found: {path}")
        r = await self._call("files_upload_v2", channel=place.channel, thread_ts=place.thread, file=str(path), initial_comment=caption or None)
        return Ref(place, r["file"]["id"])  # the file's ID: Slack posts the message later and doesn't say its ts

    async def react(self, ref, emoji):
        try:
            await self._call("reactions_add", channel=ref.place.channel, timestamp=ref.id, name=EMOJI.get(emoji, emoji.strip(":")))
        except ChatError:
            pass  # decoration

    async def private(self, user_id):
        return Place((await self._call("conversations_open", users=user_id))["channel"]["id"])

    async def open_thread(self, ref, title):
        return Place(ref.place.channel, ref.place.thread or ref.id)  # it begins with the first answer; it has no title
