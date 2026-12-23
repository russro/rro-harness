"""The whole idea in one file: a message comes in, an agent works on it, the answer goes back.

Shows four features from features/: live status with a Stop button, one job at a time with a queue,
a conversation that goes on, and one channel where all its work shows. Works with any ChatApp and any Agent.

    export DISCORD_TOKEN=...  CHANNEL_ID=...  USER_ID=...
    uv run --extra discord python -m examples.minimal_bot

The agent runs commands as you, without asking (see "Security model" in README.md).
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from agents.base import Agent
from chat.base import Button, ChatApp, ChatError, Click, Event, Message, Place

SOUND = {".ogg", ".mp3", ".m4a", ".wav"}
STOP = Button("Stop", "stop")
PROBLEMS = {"limit": "The usage limit is reached. Please try again later.",
            "login": "The agent has to be logged in again on its machine.",
            "failed": "That didn't work.", "stopped": "Stopped."}


class MinimalBot:
    def __init__(self, chat: ChatApp, agent: Agent, every: float = 5, hear=None, home: Place | None = None):
        """hear: a function from a recording to its text, such as text_of in harnesses/transcriber.
        home: the agent's own channel. Work it was asked for elsewhere shows there too, with the Stop button."""
        self.chat, self.agent, self.every, self.hear = chat, agent, every, hear
        self.waiting: asyncio.Queue[Message] = asyncio.Queue()
        self.home, self.resume = home, False
        self.status = None  # the message that says "Working"

    async def run(self) -> None:
        worker = asyncio.create_task(self._work())
        listener = asyncio.create_task(self.chat.run(self.on_event))
        done, rest = await asyncio.wait({worker, listener}, return_when=asyncio.FIRST_COMPLETED)
        for task in rest:
            task.cancel()
        for task in done:
            task.result()  # a crash in either one must not go unnoticed

    async def on_event(self, event: Event) -> None:
        """Only sorts, never works: a Stop has to get through while the agent is busy."""
        if isinstance(event, Click):
            if event.value == STOP.value and event.on == self.status:
                await self.agent.stop()
            return
        await self.chat.react(event.ref, "👀")
        await self.waiting.put(event)

    async def _work(self) -> None:
        while True:
            message = await self.waiting.get()
            try:
                await self.answer(message)
            except ChatError as e:  # one message that can't be delivered must not end the bot
                print(f"[bot] {e}")

    async def answer(self, message: Message) -> None:
        place = message.ref.place
        seen = place
        if self.home and place.channel != self.home.channel:
            seen = self.home
            await self.chat.send(seen, f"💬 {message.sender_name}, elsewhere: {' '.join(message.text.split())[:150]}")
        self.status = (await self.chat.send(seen, "Working · 0 s", [STOP]))[-1]
        clock = asyncio.create_task(self._clock(self.status))
        try:
            files = "".join([await self._file(p) for p in message.files])
            answer = await self.agent.ask(f"{message.sender_name}: {message.text}{files}", self.resume)
        finally:
            clock.cancel()
            await asyncio.gather(clock, return_exceptions=True)
            status, self.status = self.status, None
            try:
                await self.chat.delete(status)
            except ChatError as e:  # a status that stays is ugly; an answer that is lost is worse
                print(f"[bot] {e}")
        if answer.problem:
            print(f"[bot] {answer.problem}: {answer.text[-500:]}")  # details for the log, not for the chat
        else:
            self.resume = True
        await self.chat.send(place, PROBLEMS.get(answer.problem) or answer.text or "(no answer)", reply_to=message.ref.id)

    async def _file(self, path: Path) -> str:
        text = await self.hear(path) if self.hear and path.suffix in SOUND else None
        return f"\n[file: {path}]" + (f"\n[what is said in it, transcribed automatically]\n{text}" if text else "")

    async def _clock(self, status) -> None:
        seconds = 0.0
        while True:
            await asyncio.sleep(self.every)
            seconds += self.every
            try:
                await self.chat.edit(status, f"Working · {seconds:.0f} s", [STOP])
            except ChatError:
                pass  # the next one will do


def main() -> None:
    import yaml

    from agents.base import CommandAgent
    from chat.discord_app import DiscordChat

    root = Path(__file__).resolve().parent.parent
    backend = yaml.safe_load((root / "config.example.yaml").read_text())["backends"]["claude"]
    workspace = Path.home() / "minimal-bot"
    workspace.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "DISCORD_TOKEN"}  # the agent has no need for it
    hear = None
    if os.environ.get("TRANSCRIBE"):  # the worker of harnesses/transcriber is running
        from harnesses.transcriber.transcriber import text_of as hear
    chat = DiscordChat(os.environ["DISCORD_TOKEN"], {os.environ["CHANNEL_ID"]: {os.environ["USER_ID"]}}, workspace / "downloads")
    asyncio.run(MinimalBot(chat, CommandAgent("claude", backend, "sonnet", str(workspace), env), hear=hear).run())


if __name__ == "__main__":
    main()
