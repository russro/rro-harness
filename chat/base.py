"""What a chat app must be able to do. One subclass per app: Discord, Slack, Telegram, ...

Nothing outside chat/ knows which app it is talking to. To add one, copy memory.py (the smallest
complete example), fill in the abstract methods, and run tests/test_chat.py against it.

IDs are strings, because Slack's look like "1700000000.000100". A thread is part of the place, not
an ID of its own, because Slack knows a thread only together with its channel.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Sequence, Union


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


@dataclass
class Click:
    on: Ref  # the message with the button
    user_id: str
    user_name: str
    value: str


Event = Union[Message, Click]
ANSWER_WITHIN = 2 * 86400  # seconds. A later click could be an accident, on a question nobody thinks of any more
TOO_OLD = "This question is old and has expired, so nothing happens. Ask me again if you still want it."
Handler = Callable[[Event], Awaitable[None]]


class ChatError(Exception):
    """The app refused something. The text is written for the agent, so that it can react."""


class Unreachable(ChatError):
    """The app doesn't respond. Nothing is wrong with the message: try later, or elsewhere (spare.py)."""


def split_text(text: str, limit: int) -> list[str]:
    """Pieces under the app's length limit, cut at a line break or a space where possible."""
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

    def __init__(self, people: dict[str, set[str]]):
        """people: channel ID -> IDs of the users whose messages may reach the agent there."""
        self.people = people

    def allows(self, place: Place, user_id: str) -> bool:
        """An agent with a shell obeys whoever can write to it. So nobody listed means nobody, not everybody."""
        return user_id in self.people.get(place.channel, set())

    @staticmethod
    def expired(sent: float, value: str) -> bool:
        """Whether a click comes too late. sent: when the message with the button was written, in Unix time. Stop always counts."""
        return value != "stop" and time.time() - sent > ANSWER_WITHIN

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

    async def open_thread(self, ref: Ref, title: str) -> Place:
        """A thread under a message. Without threads the talk goes on in the same place."""
        return ref.place
