"""Slack, through Socket Mode (an outgoing connection: no public address needed).

NOT YET RUN AGAINST A REAL WORKSPACE: written from Slack's documentation and tested with a stand-in.

Setup at https://api.slack.com/apps: switch on Socket Mode (gives the app token, xapp-..., scope connections:write),
switch on Interactivity and the events message.channels and message.groups, install the app (gives the bot token, xoxb-...),
and invite it to the channel. Bot scopes: chat:write, channels:history, groups:history, files:read, files:write,
reactions:write, users:read. Needs the extra: uv sync --extra slack

Different from Discord: a message is known by its time ("ts") and only together with its channel; there is no reply
link, only threads; a bot can edit and delete only its own messages.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import aiohttp
import httpx
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp
from slack_sdk.errors import SlackApiError

from chat.base import TOO_OLD, ChatApp, ChatError, Click, Message, Place, Ref, Unreachable

EMOJI = {"👀": "eyes", "✅": "white_check_mark", "⚠️": "warning", "❌": "x"}  # Slack wants names
GONE = {"service_unavailable", "internal_error", "fatal_error", "request_timeout"}  # Slack's trouble, not the message's


class SlackChat(ChatApp):
    name = "slack"
    max_len = 3000  # of the block that stands above buttons; plain messages could be longer

    def __init__(self, bot_token: str, app_token: str, people: dict[str, set[str]], downloads: Path, client=None):
        super().__init__(people)
        self.bot_token, self.app_token, self.downloads = bot_token, app_token, Path(downloads)
        self.client, self.handler, self.socket = client, None, None
        self.names: dict[str, str] = {}

    # --- connection ---
    async def run(self, handler):
        self.handler = handler
        app = AsyncApp(token=self.bot_token)
        self.client = app.client
        app.event("message")(self.on_message)
        app.action({"type": "button"})(self.on_click)
        self.socket = AsyncSocketModeHandler(app, self.app_token)
        await self.socket.start_async()  # reconnects by itself

    async def close(self):
        if self.socket:
            await self.socket.close_async()

    # --- incoming ---
    @staticmethod
    def place_of(channel: str, msg: dict) -> Place:
        thread = msg.get("thread_ts")
        return Place(channel, thread if thread != msg.get("ts") else None)  # the first message of a thread stands in the channel

    async def on_message(self, event):
        written = event.get("subtype") in (None, "file_share", "thread_broadcast")  # not edits, deletions, "X joined"
        place, user = self.place_of(event["channel"], event), event.get("user", "")
        if not written or event.get("bot_id") or not self.allows(place, user):
            return
        # Bolt has already told Slack that the event arrived, so a large file may take its time
        files = [f for f in [await self._save(event["ts"], f) for f in event.get("files", [])] if f]
        await self.handler(Message(Ref(place, event["ts"]), user, await self._name(user), event.get("text", ""), files=files))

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
        if not url:
            return None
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
            return await getattr(self.client, method)(**args)
        except SlackApiError as e:
            why = e.response["error"]
            gone = why in GONE or (getattr(e.response, "status_code", None) or 0) >= 500
            raise (Unreachable if gone else ChatError)(f"Slack refused {method}: {why}") from e
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            raise Unreachable(f"Slack does not respond to {method}: {e or type(e).__name__}") from e

    @staticmethod
    def _blocks(text, buttons):
        if not buttons:
            return []  # empty, not left out: an edit then takes the old buttons away
        return [{"type": "section", "text": {"type": "mrkdwn", "text": text}},
                {"type": "actions", "elements": [
                    {"type": "button", "text": {"type": "plain_text", "text": b.text[:75]}, "value": b.value[:2000], "action_id": f"button-{i}"}
                    for i, b in enumerate(buttons)]}]

    async def _send(self, place, text, buttons, reply_to):
        r = await self._call("chat_postMessage", channel=place.channel, thread_ts=place.thread, text=text, blocks=self._blocks(text, buttons))
        return Ref(place, r["ts"])

    async def edit(self, ref, text, buttons=()):
        text = text[:self.max_len]
        await self._call("chat_update", channel=ref.place.channel, ts=ref.id, text=text, blocks=self._blocks(text, buttons))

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

    async def open_thread(self, ref, title):
        return Place(ref.place.channel, ref.place.thread or ref.id)  # it begins with the first answer; it has no title
