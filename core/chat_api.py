"""Lets the bridge run on any ChatApp whose message IDs are numbers, such as Discord (chat/discord_app.py).

The bridge was written for Telegram and speaks its shapes. This class has the same methods as TelegramAPI and
translates, so nothing else in core/ has to know. Slack's IDs don't fit the bridge's database: there, start from
examples/minimal_bot.py, which uses a ChatApp directly.

What is said in a thread reaches the agent as if it stood in the channel, and the answer goes to the channel.
"""
from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

from chat.base import ChatApp, ChatError, Click, Place, Ref
from core import config
from core.log import setup as log_setup

log = log_setup("bridge")


class ChatAppAPI:
    def __init__(self, app: ChatApp, wait: float = 25):
        self.app, self.wait, self.max_len = app, wait, app.max_len
        self.inbox: asyncio.Queue[dict] = asyncio.Queue()
        self.task: asyncio.Task | None = None
        self.n = 0

    # --- incoming ---
    async def hear(self, event) -> None:
        place = event.on.place if isinstance(event, Click) else event.ref.place
        msg = {"chat": {"id": int(place.channel)}, "date": int(time.time())}
        if isinstance(event, Click):  # a click has no message of its own: a number that no message can have
            self.n += 1
            msg.update(message_id=-(time.time_ns() // 1000 + self.n), text=f'[clicked "{event.value}"]',
                       reply_to_message={"message_id": int(event.on.id)}, **{"from": self.sender(event.user_id, event.user_name)})
        else:
            first, *others = event.files or [None]
            text = "\n".join([event.text, *(f"<file: {p}>" for p in others)]).strip()  # the bridge keeps one file per message
            msg.update(message_id=int(event.ref.id), text=text, **{"from": self.sender(event.sender_id, event.sender_name)})
            if event.reply_to:
                msg["reply_to_message"] = {"message_id": int(event.reply_to)}
            if first:
                msg["document"] = {"file_id": str(first), "file_name": first.name, "file_size": first.stat().st_size}
        self.n += 1
        await self.inbox.put({"update_id": self.n, "message": msg})

    @staticmethod
    def sender(user_id: str, name: str) -> dict:
        return {"id": int(user_id), "first_name": name, "is_bot": False}

    async def get_me(self) -> dict:
        self.task = asyncio.create_task(self.app.run(self.hear))
        return {"id": 0, "username": self.app.name}

    async def get_updates(self, offset) -> list[dict]:
        if self.task and self.task.done():  # a wrong token, or the connection is gone for good
            why = "closed" if self.task.cancelled() else type(self.task.exception()).__name__  # not its text: it may hold the token
            log.error(f"{self.app.name} connection ended ({why}); trying again in 30 s")
            await asyncio.sleep(30)
            await self.get_me()
        try:
            return [await asyncio.wait_for(self.inbox.get(), self.wait)]
        except asyncio.TimeoutError:
            return []

    async def download(self, file_id: str, dest: Path) -> bool:
        """The chat app has saved it already."""
        config.private_dir(dest.parent)
        shutil.move(file_id, dest)
        return True

    async def close(self) -> None:
        await self.app.close()
        if self.task:
            self.task.cancel()

    # --- outgoing ---
    async def _try(self, what: str, action):
        try:
            return await action
        except (ChatError, ValueError) as e:
            log.warning(f"{what} failed: {e}")
            return None

    def _sent(self, ref: Ref | None, text: str) -> dict | None:
        return ref and {"message_id": int(ref.id), "chat": {"id": int(ref.place.channel)}, "date": int(time.time()), "text": text,
                        "from": {"id": 0, "first_name": self.app.name, "is_bot": True}}

    async def send_message(self, chat_id: str, text: str, reply_to: int | None = None):
        refs = await self._try("send", self.app.send(Place(str(chat_id)), text, reply_to=str(reply_to) if reply_to else None))
        return self._sent(refs[0] if refs else None, text)

    async def send_file(self, chat_id: str, path: Path, caption: str | None = None):
        return self._sent(await self._try("send_file", self.app.send_file(Place(str(chat_id)), path, caption or "")), caption or "")

    async def edit_message(self, chat_id: str, message_id: int, text: str):
        return await self._try("edit", self._done(self.app.edit(Ref(Place(str(chat_id)), str(message_id)), text)))

    async def delete_message(self, chat_id: str, message_id: int):
        return await self._try("delete", self._done(self.app.delete(Ref(Place(str(chat_id)), str(message_id)))))

    @staticmethod
    async def _done(action) -> bool:
        await action
        return True
