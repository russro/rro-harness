"""Discord, through its gateway (an outgoing connection: no public address needed).

Setup: create an app at https://discord.com/developers/applications, switch on "Message Content
Intent" under Bot, and invite it with the permissions View Channels, Send Messages, Send Messages in
Threads, Create Public Threads, Attach Files, Add Reactions and Read Message History.
Needs the extra: uv sync --extra discord
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import aiohttp
import discord

from chat.base import TOO_OLD, ChatApp, ChatError, Click, Message, Place, Ref, Unreachable

GONE = (discord.DiscordServerError, aiohttp.ClientError, asyncio.TimeoutError, OSError)
FAILED = (discord.HTTPException, *GONE)


def failed(what: str, e: Exception) -> ChatError:
    return (Unreachable if isinstance(e, GONE) else ChatError)(f"{what}: {e or type(e).__name__}")


class DiscordChat(ChatApp):
    name = "discord"
    max_len = 2000

    def __init__(self, token: str, people: dict[str, set[str]], downloads: Path):
        super().__init__(people)
        self.token, self.downloads = token, Path(downloads)
        self.handler = None
        intents = discord.Intents.default()
        intents.message_content = True
        self.client = discord.Client(intents=intents, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False))
        self.client.event(self.on_message)
        self.client.event(self.on_interaction)

    # --- connection ---
    async def run(self, handler):
        self.handler = handler
        await self.client.start(self.token)  # reconnects by itself

    async def close(self):
        await self.client.close()

    # --- incoming ---
    @staticmethod
    def place_of(channel) -> Place:
        """A Discord thread is a channel with an ID of its own and a parent."""
        parent = getattr(channel, "parent_id", None) if isinstance(channel, discord.Thread) else None
        return Place(str(parent), str(channel.id)) if parent else Place(str(channel.id))

    async def on_message(self, msg):
        place = self.place_of(msg.channel)
        written = msg.type in (discord.MessageType.default, discord.MessageType.reply)  # not "X started a thread"
        if msg.author.bot or not written or not self.allows(place, str(msg.author.id)):
            return
        ref = msg.reference
        await self.handler(Message(
            ref=Ref(place, str(msg.id)), sender_id=str(msg.author.id), sender_name=msg.author.display_name,
            text=msg.content, reply_to=str(ref.message_id) if ref and ref.message_id else None,
            files=[await self._save(msg, a) for a in msg.attachments],
            sent=discord.utils.snowflake_time(msg.id).timestamp()))

    async def _save(self, msg, attachment) -> Path:
        self.downloads.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = Path(attachment.filename.replace("\\", "/")).name.lstrip(".") or "file"  # the sender chose it
        dest = self.downloads / f"{msg.id}_{attachment.id}_{name}"  # two files of one name don't overwrite each other
        await attachment.save(dest)
        return dest

    async def on_interaction(self, inter):
        if inter.type != discord.InteractionType.component:
            return
        place = self.place_of(inter.channel)
        if not self.allows(place, str(inter.user.id)):
            await inter.response.send_message("These buttons are not for you.", ephemeral=True)
            return
        if self.expired(discord.utils.snowflake_time(inter.message.id).timestamp(), inter.data["custom_id"]):
            await inter.response.send_message(TOO_OLD, ephemeral=True)
            return
        await inter.response.defer()  # first: Discord shows an error after 3 seconds without an answer
        await self.handler(Click(Ref(place, str(inter.message.id)), str(inter.user.id), inter.user.display_name,
                                 inter.data["custom_id"]))

    # --- outgoing ---
    async def _channel(self, place: Place):
        cid = int(place.thread or place.channel)
        try:
            return self.client.get_channel(cid) or await self.client.fetch_channel(cid)
        except FAILED as e:
            raise failed(f"cannot open channel {cid}", e) from e
        except AttributeError as e:  # discord.py before its first login
            raise Unreachable("not connected to Discord yet") from e

    async def _message(self, ref: Ref):
        return (await self._channel(ref.place)).get_partial_message(int(ref.id))

    @staticmethod
    def _view(buttons):
        if not buttons:
            return None
        view = discord.ui.View(timeout=None)
        for b in buttons:
            view.add_item(discord.ui.Button(label=b.text[:80], custom_id=b.value[:100]))
        view.stop()  # clicks come through on_interaction, so they still work after a restart
        return view

    async def _send(self, place, text, buttons, reply_to):
        extra = {}
        if buttons:
            extra["view"] = self._view(buttons)
        if reply_to:
            extra["reference"] = discord.MessageReference(
                message_id=int(reply_to), channel_id=int(place.thread or place.channel), fail_if_not_exists=False)
        try:
            msg = await (await self._channel(place)).send(text, **extra)
        except FAILED as e:
            raise failed("Discord did not take the message", e) from e
        return Ref(place, str(msg.id))

    async def edit(self, ref, text, buttons=()):
        try:
            await (await self._message(ref)).edit(content=text[:self.max_len], view=self._view(buttons))
        except FAILED as e:
            raise failed(f"could not edit message {ref.id}", e) from e

    async def delete(self, ref):
        try:
            await (await self._message(ref)).delete()
        except discord.NotFound:
            pass  # already gone
        except FAILED as e:
            raise failed(f"could not delete message {ref.id}", e) from e

    async def send_file(self, place, path, caption=""):
        path = Path(path)
        if not path.is_file():
            raise ChatError(f"file not found: {path}")
        file = discord.File(path)
        try:
            msg = await (await self._channel(place)).send(caption[:self.max_len] or None, file=file)
        except FAILED as e:
            raise failed(f"Discord did not take {path.name} ({path.stat().st_size / 1e6:.1f} MB)", e) from e
        return Ref(place, str(msg.id))

    async def react(self, ref, emoji):
        try:
            await (await self._message(ref)).add_reaction(emoji)
        except (ChatError, *FAILED):
            pass  # decoration

    async def typing(self, place):
        try:
            await (await self._channel(place)).typing()
        except (ChatError, *FAILED):
            pass  # decoration

    async def private(self, user_id):
        try:
            user = self.client.get_user(int(user_id)) or await self.client.fetch_user(int(user_id))
            return Place(str((user.dm_channel or await user.create_dm()).id))
        except FAILED as e:
            raise failed("could not open a direct message", e) from e
        except AttributeError as e:
            raise Unreachable("not connected to Discord yet") from e

    async def open_thread(self, ref, title):
        if ref.place.thread:
            return ref.place  # no threads inside threads
        try:
            thread = await (await self._message(ref)).create_thread(name=title[:100] or "Working", auto_archive_duration=60)
        except FAILED as e:
            if getattr(e, "code", None) != 160004:
                raise failed("could not open a thread", e) from e
            return Place(ref.place.channel, ref.id)  # there is one already; its ID is that of the message
        return Place(ref.place.channel, str(thread.id))
