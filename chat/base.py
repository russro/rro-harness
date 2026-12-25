"""What a chat app must be able to do. One subclass per app: Discord, Slack, Telegram, ...

Nothing outside chat/ knows which app it is talking to. To add one, copy memory.py (the smallest
complete example), fill in the abstract methods, and run tests/test_chat.py against it.

IDs are strings, because Slack's look like "1700000000.000100". A thread is part of the place, not
an ID of its own, because Slack knows a thread only together with its channel.
"""
from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Protocol, Sequence, Union


@dataclass(frozen=True)
class Place:
    channel: str
    thread: str | None = None


@dataclass(frozen=True)
class Ref:
    """One message: where it is and its ID there. Enough to edit, delete or answer it."""
    place: Place
    id: str


@dataclass(frozen=True)
class Button:
    text: str   # what people see
    value: str  # what comes back in Click.value


@dataclass
class Message:
    ref: Ref
    sender_id: str
    sender_name: str
    text: str
    from_bot: bool = False
    reply_to: str | None = None
    files: list[Path] = field(default_factory=list)  # already downloaded
    sent: float = field(default_factory=time.time, compare=False)  # when it was written, in Unix time
    late: bool = field(default=False, compare=False)  # fetched afterwards, because it was missed when it was written


@dataclass
class Click:
    on: Ref  # the message with the button
    user_id: str
    user_name: str
    value: str


@dataclass
class Edited:
    """Somebody changed a message. Only for a handler that asked for it with chat.changes = True."""
    ref: Ref
    text: str


@dataclass
class Deleted:
    """A message is gone. Only for a handler that asked for it with chat.changes = True."""
    ref: Ref


Event = Union[Message, Click, Edited, Deleted]
ANSWER_WITHIN = 2 * 86400  # seconds. A later click could be an accident, on a question nobody thinks of any more
TOO_OLD = "This question is old and has expired, so nothing happens. Ask me again if you still want it."
Handler = Callable[[Event], Awaitable[None]]


class ChatError(Exception):
    """The app refused something. The text is written for the agent, so that it can react."""


class Unreachable(ChatError):
    """The app doesn't respond. Nothing is wrong with the message: try later, or elsewhere (spare.py)."""


class Bookmarks(Protocol):
    """What a chat app must know to fetch what it missed. engine/store.py is one."""
    def last(self, channel: str) -> str | None: """ID up to which everything in the channel is known; None at the very first start."""
    def mark(self, channel: str, id: str) -> None: """Everything up to here is known now."""
    def knows(self, channel: str, id: str) -> bool: """Whether this message is stored already."""
    def threads(self, channel: str) -> list[str]: """Threads that were used lately: a channel's history doesn't show what was written in them."""
    def waiting(self, channel: str) -> list[Ref]: """Messages nobody has worked on yet. If one was deleted meanwhile, it needs no answer."""


FENCE = re.compile(r"^ {0,3}(```+|~~~+)(.*)$", re.M)


def split_text(text: str, limit: int) -> list[str]:
    """Pieces under the app's length limit, cut at a line break or a space where possible. A code block that is cut goes on as one."""
    if limit < 60 or len(text) <= limit or not FENCE.search(text):
        return _cut(text, limit)
    pieces, opened = [], ""
    for piece in _cut(text, limit - 40):  # room for the marks
        start, now = opened, opened
        for m in FENCE.finditer(piece):
            now = "" if now and not m[2].strip() and m[1].startswith(now.split()[0][:3]) else now or (m[1] + m[2].strip())[:30]
        pieces.append((f"{start}\n" if start else "") + piece + ("\n" + re.match("`+|~+", now)[0][:8] if now else ""))
        opened = now
    return pieces


def _cut(text: str, limit: int) -> list[str]:
    pieces = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        pieces.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text or not pieces:
        pieces.append(text)
    return pieces


class ChatApp(ABC):
    name = "?"
    max_len = 2000
    edit_gap = 0.0      # seconds between two edits that the app allows, all channels together. A status clock goes by it
    changes = False     # True: the handler also gets Edited and Deleted, from an app that reports them
    bookmarks: Bookmarks | None = None  # with it, an app that can do so fetches what it missed (`catches_up`)
    catches_up = False

    def __init__(self, people: dict[str, set[str]]):
        """people: channel ID -> IDs of the users whose messages may reach the agent there."""
        self.people = people

    def allows(self, place: Place, user_id: str) -> bool:
        """An agent with a shell obeys whoever can write to it. So nobody listed means nobody, not everybody."""
        return user_id in self.people.get(place.channel, set())

    @staticmethod
    def expired(sent: float, value: str) -> bool:
        """Whether a click comes too late. sent: when the message with the button was written, in Unix time. Stop and Cancel always count."""
        return value not in ("stop", "cancel") and time.time() - sent > ANSWER_WITHIN

    # --- every app needs these ---
    @abstractmethod
    async def run(self, handler: Handler) -> None:
        """Connect and pass on every allowed message and click, until close()."""

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def _send(self, place: Place, text: str, buttons: Sequence[Button], reply_to: str | None) -> Ref:
        """Send one message that is known to fit."""

    @abstractmethod
    async def edit(self, ref: Ref, text: str, buttons: Sequence[Button] = ()) -> None:
        """Replace text and buttons. Without buttons the old ones go away."""

    @abstractmethod
    async def delete(self, ref: Ref) -> None: ...

    @abstractmethod
    async def send_file(self, place: Place, path: Path, caption: str = "") -> Ref: ...

    # --- the same for every app ---
    async def send(self, place: Place, text: str, buttons: Sequence[Button] = (), reply_to: str | None = None) -> list[Ref]:
        """Send text of any length. Buttons go under the last piece, the reply link on the first."""
        pieces = split_text(text, self.max_len)
        refs = []
        for i, piece in enumerate(pieces):
            last = i == len(pieces) - 1
            refs.append(await self._send(place, piece, buttons if last else (), reply_to if i == 0 else None))
        return refs

    # --- extras: an app without them still works ---
    async def react(self, ref: Ref, emoji: str) -> None:
        """Decoration, so doing nothing is fine."""

    async def typing(self, place: Place) -> None:
        """Decoration, so doing nothing is fine."""

    async def private(self, user_id: str) -> Place:
        """Where only this person reads. An app without it must say so, never answer somewhere else."""
        raise ChatError(f"{self.name} can't write to one person alone")

    async def open_thread(self, ref: Ref, title: str) -> Place:
        """A thread under a message. Without threads the talk goes on in the same place."""
        return ref.place
