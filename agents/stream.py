"""Agents that report what they do as JSON lines: exact sessions, context size, usage limits by their events and not by their words.

    ClaudeAgent   Claude Code. Also takes messages while it works.
    CodexAgent    Codex. NOT YET RUN WITH A LOGIN: codex-cli 0.180.0 accepts the command line, the events are from its documentation.

Another command with such output: a subclass of StreamAgent with argv(), given() and event().

Permissions: both start with the strictest mode in which they still work alone (`PERMISSIONS`). What is not allowed is refused, nobody is
asked. Allow more on purpose, with `permissions=` or `args=`: see "Security model" in README.md.
"""
from __future__ import annotations

import asyncio
import json
import time
from abc import abstractmethod

from agents.base import Agent, Answer, Capabilities
from agents.process import Tree


class StreamAgent(Agent):
    COMMAND = ""
    PERMISSIONS: tuple[str, ...] = ()
    LOGIN: tuple[str, ...] = ("not logged in", "/login")  # in its error output, when it ended before it began
    keep_open = False   # the input stays open for steer()
    READ_WITHIN = 60    # seconds after an answer for the agent to take up a message it was given in the last moment
    LEFTOVER = 2        # seconds to go on reading after the agent has ended. Something it started may still hold the output open

    def __init__(self, workspace: str, model: str = "", args=(), permissions=None, env: dict | None = None, timeout: float | None = 3600,
                 command=None):
        """command: the program, as a list, if it is not simply COMMAND. timeout: seconds for one run, None for no limit."""
        self.name = self.provider = self.COMMAND
        self.workspace, self.model, self.args, self.env, self.timeout = str(workspace), model, list(args), env, timeout
        self.permissions = list(self.PERMISSIONS if permissions is None else permissions)
        self.program = list(command or [self.COMMAND])
        self._p = self._tree = None
        self._reset("")

    # --- what differs between commands ---
    @abstractmethod
    def argv(self, session: str | None, model: str) -> list[str]:
        """The command line, without the prompt."""

    @abstractmethod
    def given(self, prompt: str) -> bytes:
        """What goes into its input for one message."""

    @abstractmethod
    def event(self, e: dict) -> None:
        """Read one line of its output: fill self.answer, set self.step, call self._finished() at the end of an answer."""

    # --- the same for all ---
    def _reset(self, session):
        self.answer = Answer("", session=session or None)
        self.texts: list[str] = []
        self.waiting: dict[str, str] = {}  # steered text -> its key, until the agent has read it
        self.done, self.why, self.open, self.step = False, None, False, ""
        self.last_event = time.monotonic()

    async def ask(self, prompt, resume=False):
        """The simple interface: this object remembers its own last session."""
        return await self.work(prompt, self.answer.session if resume else None)

    async def work(self, prompt, session=None, model=None):
        self._reset(session)
        self._tree = tree = Tree()
        self._p = p = await asyncio.create_subprocess_exec(
            *self.program, *self.argv(session, model or self.model), cwd=self.workspace, env=tree.env(self.env), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
        errors = bytearray()
        readers = [asyncio.ensure_future(self._lines(p.stdout)), asyncio.ensure_future(self._tail(p.stderr, errors))]
        clean = False
        tree.began(p.pid)
        try:
            self._began(p.pid)
            self.open = True
            self._write(prompt)
            if not self.keep_open:
                self._close()
            await asyncio.wait_for(self._until_the_end(p), self.timeout)
            await asyncio.wait(readers, timeout=self.LEFTOVER)
            clean = self.why is None
        except asyncio.TimeoutError:
            self.why = "timeout"
        finally:
            self.open, self.group = False, None
            if clean:
                tree.close()
            else:  # stopped, too slow, or the bot itself is being ended
                await asyncio.to_thread(tree.end)
            for r in readers:
                r.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
        a, a.text = self.answer, "\n\n".join(t for t in self.texts if t).strip()
        if self.why:
            a.problem = self.why
        elif not a.problem and (p.returncode or not self.done):
            a.problem = "failed"
        if a.problem == "failed" and not a.text:
            said = errors.decode(errors="replace").strip()
            if not a.tokens and any(w in said.lower() for w in self.LOGIN):
                a.problem = "login"
            a.text = said or f"it ended with code {p.returncode} and no answer"
        return a

    async def _until_the_end(self, p):
        while p.returncode is None:
            if self.done and self.open and (not self.waiting or time.monotonic() - self.last_event > self.READ_WITHIN):
                self._close()
            await asyncio.wait([asyncio.ensure_future(p.wait())], timeout=0.1)

    async def _lines(self, stream):
        rest = bytearray()
        while chunk := await stream.read(1 << 16):  # not readline(): a line can be many megabytes long
            rest += chunk
            *lines, last = rest.split(b"\n")
            rest = bytearray(last)
            for line in lines:
                self._line(line)
        self._line(bytes(rest))

    def _line(self, line: bytes):
        try:
            e = json.loads(line)
        except ValueError:
            return
        if isinstance(e, dict):
            self.last_event = time.monotonic()
            self.event(e)

    @staticmethod
    async def _tail(stream, into: bytearray):
        while chunk := await stream.read(1 << 14):
            into += chunk
            del into[:-4000]

    def _write(self, text: str):
        try:
            self._p.stdin.write(self.given(text))
        except (ConnectionError, RuntimeError):
            pass  # it has just ended; what it didn't read is not in Answer.read

    def _close(self):
        self.open = False
        try:
            self._p.stdin.close()
        except (ConnectionError, RuntimeError):
            pass

    def _finished(self):
        self.done = True
        if self.open and not self.waiting:  # at once, not at the next look: nothing may slip in between
            self._close()

    async def steer(self, key, text):
        if not (self.can.steer and self.open):
            return False
        self.done = False
        self.waiting[text] = key
        self._write(text)
        return True

    async def stop(self):
        if self._p and self._p.returncode is None:
            self.why = "stopped"
            self.open = False
            await asyncio.to_thread(self._tree.end)


class ClaudeAgent(StreamAgent):
    COMMAND = "claude"
    PERMISSIONS = ("--permission-mode", "dontAsk")  # only what its settings or --allowedTools permit
    can = Capabilities(sessions=True, steer=True, models=True, context_size=True, limit_reset=True)
    keep_open = True

    def argv(self, session, model):
        return ["--print", "--verbose", "--output-format", "stream-json", "--input-format", "stream-json", "--replay-user-messages",
                *(["--model", model] if model else []), *(["--resume", session] if session else []), *self.permissions, *self.args]

    def given(self, prompt):
        return json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}}).encode() + b"\n"

    def event(self, e):
        a, kind, message = self.answer, e.get("type"), e.get("message") or {}
        a.session = e.get("session_id") or a.session
        if kind == "user" and e.get("isReplay"):  # it has taken this message up
            c = message.get("content")
            said = c if isinstance(c, str) else "".join(b.get("text", "") for b in c or [] if isinstance(b, dict))
            if key := self.waiting.pop(said, None):
                a.read |= {key}
        elif kind == "assistant" and not e.get("parent_tool_use_id"):
            u = message.get("usage") or {}
            a.tokens = sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")) or a.tokens
            for b in message.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    self.step = f"{b.get('name')}: {(b.get('input') or {}).get('description') or ''}".strip(": ")
        elif kind == "rate_limit_event":
            info = e.get("rate_limit_info") or {}
            a.resets_at = float(info.get("resetsAt") or 0) or None if info.get("status") == "rejected" else None
        elif kind == "result":
            a.window = max([m.get("contextWindow") or 0 for m in (e.get("modelUsage") or {}).values()], default=0) or a.window
            self.texts.append(str(e.get("result") or ""))
            a.problem = None
            if e.get("is_error"):
                status, said = e.get("api_error_status"), self.texts[-1].lower()
                a.problem = ("limit" if status == 429 and (a.resets_at or "hit your" in said) else
                             "login" if status in (401, 403) or "/login" in said else "failed")
                self.waiting.clear()
            self._finished()


class CodexAgent(StreamAgent):
    """Can't take messages during a run. What it says of its tokens covers a whole run, not its context, so sessions are counted in runs."""
    COMMAND = "codex"
    PERMISSIONS = ("--sandbox", "read-only")  # it can read and answer. To let it change its folder: ("--sandbox", "workspace-write")
    can = Capabilities(sessions=True, models=True)
    LIMIT = ("usage limit", "rate limit", "429", "insufficient_quota")
    LOGIN = ("401", "codex login", "not logged in", "unauthorized")

    def argv(self, session, model):
        # every option stands before "resume": there it counts for both forms
        return ["exec", "--json", "--skip-git-repo-check", "-C", self.workspace, *(["--model", model] if model else []),
                *self.permissions, *self.args, *(["resume", session] if session else []), "-"]

    def given(self, prompt):
        return prompt.encode()

    def event(self, e):
        a, kind, item = self.answer, e.get("type"), e.get("item") or {}
        if kind == "thread.started":
            a.session = e.get("thread_id") or a.session
        elif kind in ("item.started", "item.completed") and item.get("type") != "agent_message":
            self.step = str(item.get("type") or "").replace("_", " ")
        elif kind == "item.completed":
            self.texts = [str(item.get("text") or "")]  # the last one is the answer, those before it are remarks on the way
        elif kind == "turn.completed":
            a.problem = None
            self._finished()
        elif kind == "turn.failed":
            why = e.get("error") or e.get("message") or ""
            why = str(why.get("message") if isinstance(why, dict) else why)
            self.texts = [why]
            low = why.lower()  # the command's own error, never what the model wrote
            a.problem = "limit" if any(w in low for w in self.LIMIT) else "login" if any(w in low for w in self.LOGIN) else "failed"
            self._finished()
