"""Two chat apps as one: the main one, and a spare that takes over while the main one doesn't respond.

    chat = WithSpare(SlackChat(...), OtherChat(...), {"C0MAIN": Place("the person's chat in the other app")})

Everything is sent to the main app. Only if that is Unreachable, the message goes to the place named for its channel, so
answers and status messages arrive there without anybody noticing the difference. What the main app refuses (too long, not
allowed) stays an error: sending it elsewhere would only hide it. A channel without a place in the spare app stays without one.

People can write in both at any time. A message on the spare is answered there. The channel IDs of the two apps must differ.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from chat.base import ChatApp, ChatError, Place, Unreachable


class WithSpare(ChatApp):
    def __init__(self, main: ChatApp, spare: ChatApp, instead: dict[str, Place], again: float = 30):
        """instead: channel of the main app -> place in the spare one. again: seconds until a lost connection is tried again."""
        super().__init__({**spare.people, **main.people})
        self.main, self.spare, self.instead, self.again = main, spare, instead, again
        self.name, self.max_len = f"{main.name}, or {spare.name}", main.max_len
        self.edit_gap, self.catches_up = max(main.edit_gap, spare.edit_gap), main.catches_up or spare.catches_up
        self.closed = False

    # what the owner of this object sets counts for both
    @property
    def changes(self):
        return self.main.changes

    @changes.setter
    def changes(self, on):
        self.main.changes = self.spare.changes = on

    @property
    def bookmarks(self):
        return self.main.bookmarks

    @bookmarks.setter
    def bookmarks(self, marks):
        self.main.bookmarks = self.spare.bookmarks = marks

    def _app(self, place: Place) -> ChatApp:
        there = {*self.spare.people, *(p.channel for p in self.instead.values())}
        return self.spare if place.channel in there else self.main

    async def _or_spare(self, place: Place, action):
        """action(app, place); on the spare if the main app doesn't respond."""
        try:
            return await action(self._app(place), place)
        except Unreachable:
            if self._app(place) is self.spare or place.channel not in self.instead:
                raise
            return await action(self.spare, self.instead[place.channel])

    # --- connection ---
    async def run(self, handler):
        await asyncio.gather(self._keep(self.main, handler), self._keep(self.spare, handler))

    async def _keep(self, app, handler):
        """One app that can't connect must not end the other."""
        while not self.closed:
            try:
                await app.run(handler)
                return
            except Exception as e:  # its text may hold a token
                print(f"[chat] {app.name}: {type(e).__name__}; trying again in {self.again:g} s")
                await asyncio.sleep(self.again)

    async def close(self):
        self.closed = True
        await asyncio.gather(self.main.close(), self.spare.close(), return_exceptions=True)

    # --- outgoing ---
    async def send(self, place, text, buttons=(), reply_to=None):
        # whole texts, not pieces: each app has a limit of its own. The reply link means nothing in the other app
        return await self._or_spare(place, lambda app, at: app.send(at, text, buttons, reply_to if at == place else None))

    async def _send(self, place, text, buttons, reply_to):
        return (await self.send(place, text, buttons, reply_to))[-1]

    async def send_file(self, place, path: Path, caption=""):
        return await self._or_spare(place, lambda app, at: app.send_file(at, path, caption))

    # A message is changed where it is: its Ref says so
    async def edit(self, ref, text, buttons=()):
        await self._app(ref.place).edit(ref, text, buttons)

    async def delete(self, ref):
        await self._app(ref.place).delete(ref)

    async def react(self, ref, emoji):
        await self._app(ref.place).react(ref, emoji)

    async def typing(self, place):
        await self._app(place).typing(place)

    async def open_thread(self, ref, title):
        try:
            return await self._app(ref.place).open_thread(ref, title)
        except ChatError:
            return ref.place
