"""What an AI agent must be able to do. Claude Code, Codex, Gemini and others differ only in their
command line, so for most of them CommandAgent and two lines in config.yaml (`backends:`) are enough.
Claude Code and Codex have classes of their own in agents/stream.py, which can do more.

Two ways to call an agent:
    ask(prompt, resume)              the simple one: "go on" means the latest conversation in the folder
    work(prompt, session, model)     for several conversations at once: goes on with exactly the session named
What an agent can do beyond that, it says in `can`. Whoever uses it looks there and never at its name.
"""
from __future__ import annotations

import asyncio
import re
import shlex
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable

from agents.process import Tree


@dataclass(frozen=True)
class Capabilities:
    sessions: bool = False       # work() can go on with one exact session. Without it every run starts fresh
    steer: bool = False          # takes messages while it works, and confirms which ones it has read
    models: bool = False         # work() obeys `model`
    context_size: bool = False   # says how full its context is, so that a session can end in time
    limit_reset: bool = False    # says when a usage limit ends


@dataclass
class Answer:
    text: str
    problem: str | None = None  # None, "limit", "login", "stopped", "timeout" or "failed"
    session: str | None = None  # what to give work() to go on
    tokens: int = 0             # in the context after the last step; 0: unknown
    window: int = 0             # how many would fit; 0: unknown
    resets_at: float | None = None        # Unix time, with problem="limit"
    read: frozenset[str] = frozenset()    # keys of the steered messages that it has confirmed


class Agent(ABC):
    name = "?"
    provider = ""  # agents with the same one share a usage limit; empty: the name
    can = Capabilities()
    group: int | None = None  # process group of what is running now
    on_start: Callable[[int], None] | None = None  # called with that group. Write it down: after a crash of the bot it is still running
    step = ""  # what it is doing right now, in a few words, for the status. Empty if it can't say

    @abstractmethod
    async def ask(self, prompt: str, resume: bool = False) -> Answer:
        """Work on the prompt. resume: go on with the last conversation instead of a new one."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop what ask() or work() is doing, and all it has started; the call then returns with problem="stopped"."""

    async def work(self, prompt: str, session: str | None = None, model: str | None = None) -> Answer:
        """Work on the prompt in exactly this session, or in a new one. Whoever can't do that starts a new one."""
        return await self.ask(prompt, False)

    def _began(self, group: int) -> None:
        """For subclasses: call it as soon as the process is there."""
        self.group = group
        if self.on_start:
            self.on_start(group)

    async def steer(self, key: str, text: str) -> bool:
        """Hand over a message during a run. True: it was passed on. Whether it was read says Answer.read."""
        return False


class CommandAgent(Agent):
    """An agent that is a command: runs it once per prompt and reads the answer from its output."""

    def __init__(self, name: str, backend: dict, model: str, workspace: str, env: dict | None = None, timeout: float | None = None):
        """backend: an entry of `backends:` in config.yaml, with `first`, `continue` and the *_patterns.
        For work() to go on with one exact session it also needs `resume`, a command with {session}, and `session_pattern`,
        a regular expression whose first group finds the session's ID in the output."""
        self.name, self.backend, self.model, self.workspace, self.env = name, backend, model, workspace, env
        self.timeout = timeout
        self.can = Capabilities(sessions=bool(backend.get("resume") and backend.get("session_pattern")),
                                models=any("{model}" in backend.get(k, "") for k in ("first", "resume")))
        self._process = None
        self._stopped = False

    def command(self, prompt: str, resume: bool, session: str = "", model: str | None = None) -> list[str]:
        """The template is cut into words first and filled in afterwards, so no prompt can add words or reach a shell."""
        fill = {"{prompt}": prompt, "{model}": model or self.model, "{workspace}": self.workspace, "{session}": session}
        words = shlex.split(self.backend["resume" if session else "continue" if resume else "first"])
        return [re.sub(r"\{(prompt|model|workspace|session)\}", lambda m: fill[m[0]], w) for w in words]

    async def ask(self, prompt, resume=False):
        return await self._run(self.command(prompt, resume))

    async def work(self, prompt, session=None, model=None):
        session = session if self.can.sessions else None
        answer = await self._run(self.command(prompt, False, session or "", model))
        if self.can.sessions:
            found = re.search(self.backend["session_pattern"], answer.text)
            answer.session = found[1] if found else session
        return answer

    async def _run(self, command: list[str]) -> Answer:
        self._stopped = False
        self._tree = tree = Tree()
        self._process = await asyncio.create_subprocess_exec(
            *command, cwd=self.workspace, env=tree.env(self.env), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True)
        tree.began(self._process.pid)
        try:
            self._began(self._process.pid)
            out, _ = await asyncio.wait_for(self._process.communicate(), self.timeout)
        except asyncio.TimeoutError:
            return Answer("", "timeout")
        finally:
            if self._process.returncode is None or self._stopped:  # also when the bot itself is ended in the middle
                await asyncio.to_thread(tree.end)
            tree.close()
            self.group = None
        text = out.decode(errors="replace").strip()
        return Answer(text, self._problem(self._process.returncode, text))

    def _problem(self, code: int, text: str) -> str | None:
        if self._stopped:
            return "stopped"
        if code == 0:
            return None  # an answer may well talk about rate limits
        for problem, key in (("limit", "rate_limit_patterns"), ("login", "auth_patterns")):
            if any(re.search(p, text[-2000:], re.I) for p in self.backend.get(key, [])):
                return problem
        return "failed"

    async def stop(self):
        if self._process and self._process.returncode is None:
            self._stopped = True
            await asyncio.to_thread(self._tree.end)
