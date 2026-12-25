"""A chat app that exists only in memory: for tests, and the smallest example of a subclass."""
from __future__ import annotations

import asyncio
from pathlib import Path

from chat.base import ChatApp, ChatError, Click, Deleted, Edited, Event, Message, Place, Ref


class MemoryChat(ChatApp):
    name = "memory"
    max_len = 100

    def __init__(self, people):
        super().__init__(people)
        self.shown: dict[Ref, tuple[str, tuple]] = {}  # what a person would see now: text and buttons
        self.log: list[tuple] = []                     # everything that was done, in order
        self._inbox: asyncio.Queue[Event | None] = asyncio.Queue()
        self._n = 0

    def _ref(self, place: Place) -> Ref:
        self._n += 1
        return Ref(place, str(self._n))

    async def run(self, handler):
        while (event := await self._inbox.get()) is not None:
            await handler(event)

    async def close(self):
        await self._inbox.put(None)

    async def _send(self, place, text, buttons, reply_to):
        ref = self._ref(place)
        self.shown[ref] = (text, tuple(buttons))
        self.log.append(("send", ref, text))
        return ref

    async def edit(self, ref, text, buttons=()):
        if ref not in self.shown:
            raise ChatError(f"there is no message {ref.id}")
        self.shown[ref] = (text, tuple(buttons))
        self.log.append(("edit", ref, text))

    async def delete(self, ref):
        self.shown.pop(ref, None)
        self.log.append(("delete", ref, ""))

    async def send_file(self, place, path: Path, caption=""):
        if not Path(path).is_file():
            raise ChatError(f"file not found: {path}")
        return await self._send(place, f"{caption} [{Path(path).name}]".strip(), (), None)

    async def react(self, ref, emoji):
        self.log.append(("react", ref, emoji))

    async def private(self, user_id):
        return Place(f"dm-{user_id}")

    async def open_thread(self, ref, title):
        return Place(ref.place.channel, ref.id)

    # --- what a person does ---
    async def write(self, place: Place, user_id: str, text: str) -> Ref:
        ref = self._ref(place)
        if self.allows(place, user_id):
            await self._inbox.put(Message(ref, user_id, user_id, text))
        return ref

    async def rewrite(self, ref: Ref, user_id: str, text: str) -> None:
        if self.changes and self.allows(ref.place, user_id):
            await self._inbox.put(Edited(ref, text))

    async def take_back(self, ref: Ref) -> None:
        if self.changes:
            await self._inbox.put(Deleted(ref))

    async def click(self, ref: Ref, user_id: str, value: str) -> None:
        if self.allows(ref.place, user_id):
            await self._inbox.put(Click(ref, user_id, user_id, value))
