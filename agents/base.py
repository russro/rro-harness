"""What an AI agent must be able to do. Claude Code, Codex, Gemini and others differ only in their
command line, so for most of them CommandAgent and two lines in config.yaml (`backends:`) are enough.
"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import signal
from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class Answer:
    text: str
    problem: str | None = None  # None, "limit", "login", "stopped" or "failed"


class Agent(ABC):
    name = "?"

    @abstractmethod
    async def ask(self, prompt: str, resume: bool = False) -> Answer:
        """Work on the prompt. resume: go on with the last conversation instead of a new one."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop what ask() is doing; ask() then returns with problem="stopped"."""


class CommandAgent(Agent):
    """An agent that is a command: runs it once per prompt and reads the answer from its output."""

    def __init__(self, name: str, backend: dict, model: str, workspace: str, env: dict | None = None):
        """backend: an entry of `backends:` in config.yaml, with `first`, `continue` and the *_patterns."""
        self.name, self.backend, self.model, self.workspace, self.env = name, backend, model, workspace, env
        self._process = None
        self._stopped = False

    def command(self, prompt: str, resume: bool) -> list[str]:
        """The template is cut into words first and filled in afterwards, so no prompt can add words or reach a shell."""
        fill = {"{prompt}": prompt, "{model}": self.model, "{workspace}": self.workspace}
        words = shlex.split(self.backend["continue" if resume else "first"])
        return [re.sub(r"\{(prompt|model|workspace)\}", lambda m: fill[m[0]], w) for w in words]

    async def ask(self, prompt, resume=False):
        self._stopped = False
        self._process = await asyncio.create_subprocess_exec(
            *self.command(prompt, resume), cwd=self.workspace, env=self.env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True)  # a group of its own, so that stop() reaches what the agent has started
        out, _ = await self._process.communicate()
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
            try:
                os.killpg(self._process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
