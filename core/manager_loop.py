"""Manager loop: poll the bridge, invoke an agent CLI on new messages.

Session windows: the first message in a window starts a fresh CLI session
with full context (handoff, recent chat, running agents). Messages 2..N use
the CLI's continue mode, so the agent keeps its conversation. On message N the
prompt carries a CYCLE ENDING signal and the agent writes a handoff file that
seeds the next window. Long prompts go to a file and the CLI gets a one-line
pointer to it (pointer prompt).

Run:  uv run python -m core.manager_loop            (primary)
      uv run python -m core.manager_loop --backup   (backup bot / bridge)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx

from agents.process import Tree
from core import config
from core.log import setup as log_setup

log = log_setup("manager")

STOP_WORDS = {"/stop", "stop"}
ACK_RE = re.compile(r"⏳\s+(Working|Agent working)", re.I)
EXIT_PING_RE = re.compile(r"[✅❌]\s*\[.+\]\s+.+exited\s+\d+")


# ---------------------------------------------------------------------------
# Bridge client
# ---------------------------------------------------------------------------


class Bridge:
    def __init__(self, url: str, transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(base_url=url, timeout=30, transport=transport, headers=config.bridge_headers())

    def _get(self, path: str, **params) -> list | dict:
        try:
            r = self.http.get(path, params=params)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            log.error(f"bridge GET {path} failed: {e}")
            return []

    def _post(self, path: str, payload: dict) -> dict:
        try:
            r = self.http.post(path, json=payload)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            log.error(f"bridge POST {path} failed: {e}")
            return {}

    def pending(self, limit: int = 50, after_id: int = 0) -> list[dict]:
        return self._get("/api/messages/pending", limit=limit, after_id=after_id)

    def mark(self, row_ids: list[int]) -> None:
        if row_ids:
            self._post("/api/messages/mark-addressed", {"message_ids": row_ids})

    def recent(self, limit: int = 40) -> list[dict]:
        return self._get("/api/messages", limit=limit)

    def message(self, message_id: int, chat_id: int | None = None) -> dict | None:
        params = {"message_id": message_id, "limit": 1, **({"chat_id": chat_id} if chat_id is not None else {})}
        rows = self._get("/api/messages", **params)
        return rows[0] if rows else None

    def set_tag(self, tag: str) -> None:
        self._post("/api/set-tag", {"tag": tag})

    def notify(self, text: str, chat_id: str | None = None) -> None:
        self._post("/api/send", {"message": text, **({"chat_id": chat_id} if chat_id else {})})


# ---------------------------------------------------------------------------
# Pure logic (tested in tests/test_manager_loop.py)
# ---------------------------------------------------------------------------


@dataclass
class Chats:
    personal: int
    channels: dict[int, str] = field(default_factory=dict)  # chat_id -> label
    bot_username: str = "your_bot"
    sign_as: str = ""


def filter_actionable(msgs: list[dict], chats: Chats) -> list[dict]:
    """Personal chat: everything. Channels: only messages that @mention us and
    aren't our own signed posts (otherwise two bots can ping-pong forever)."""
    out = []
    for m in msgs:
        cid, text = m.get("chat_id"), m.get("content") or ""
        if text.startswith("[System"):
            continue
        if cid == chats.personal:
            out.append({**m, "_source": "personal", "_reply_chat_id": str(cid)})
        elif cid in chats.channels:
            if f"@{chats.bot_username}" not in text:
                continue
            if chats.sign_as and text.startswith(chats.sign_as):
                continue
            out.append({**m, "_source": f"channel:{chats.channels[cid]}", "_reply_chat_id": str(cid)})
    return out


def is_stop(m: dict) -> bool:
    return (m.get("content") or "").strip().lower() in STOP_WORDS


def stop_requested(msgs: list[dict]) -> list[int]:
    return [m["id"] for m in msgs if is_stop(m)]


def attach_reply_context(msgs: list[dict], lookup) -> list[dict]:
    """Inline the text of a replied-to message so the agent doesn't have to guess.
    `lookup(message_id, chat_id)`: Telegram message ids are only unique per chat."""
    for m in msgs:
        rid = m.get("reply_to_message_id")
        if rid and (orig := lookup(rid, m.get("chat_id"))):
            m["_reply_to"] = {"sender": orig.get("sender_name"), "content": orig.get("content"),
                              "file_path": orig.get("file_path")}
    return msgs


def drop_noise(msgs: list[dict]) -> list[dict]:
    """Recent-chat context minus acks and exit pings (they crowd out real content)."""
    return [m for m in msgs if not (m.get("is_from_bot") and
                                    (ACK_RE.search(m.get("content") or "") or
                                     EXIT_PING_RE.search(m.get("content") or "")))]


class Cycle:
    """Tracks position in the session window."""

    def __init__(self, size: int):
        self.size = max(1, size)
        self.pos = 0

    @property
    def mode(self) -> str:
        return "first" if self.pos == 0 else "continue"

    @property
    def ending(self) -> bool:
        return self.pos + 1 >= self.size

    def advance(self, ok: bool) -> None:
        # a failed invocation leaves a session we can't safely --continue
        self.pos = 0 if not ok or self.pos + 1 >= self.size else self.pos + 1


def cycle_nudge(cycle: Cycle, handoff: Path) -> str:
    if not cycle.ending:
        return ""
    if cycle.size == 1:
        return (f"⚠️ STATELESS MODE: every message is a fresh session. After responding, write a "
                f"compact handoff to {handoff} (status/pending/context, under 10 lines).")
    return (f"⚠️ CYCLE ENDING: this is message {cycle.size}/{cycle.size} in your session window. "
            f"After responding, commit your changes and write a compact handoff to {handoff} "
            f"(status/pending/context, under 10 lines). The next message starts a fresh session.")


def build_prompt(mode: str, messages: list[dict], *, system: str = "", context: str = "",
                 nudges: list[str] = (), cycle_note: str = "") -> str:
    parts = [] if mode == "continue" else [system, context]
    parts.append("NEW TELEGRAM MESSAGES:\n" + json.dumps(messages, indent=1, ensure_ascii=False))
    if cycle_note:
        parts.append(cycle_note)
    if nudges:
        # recurring corrections go last: the end of the prompt is what gets read
        parts.append("REMINDERS:\n" + "\n".join(f"- {n}" for n in nudges))
    parts.append("Respond to these messages with the telegram MCP send_message tool.")
    return "\n\n---\n\n".join(p for p in parts if p)


def pointer_prompt(prompt: str, threshold: int, prompt_dir: Path) -> str:
    """CLIs choke on (and agents skim) huge -p arguments. Write long prompts to a
    file and pass a one-line pointer; task completion went up noticeably."""
    if len(prompt) <= threshold:
        return prompt
    config.private_dir(prompt_dir)
    path = prompt_dir / f"prompt_{datetime.now(timezone.utc):%Y%m%d_%H%M%S_%f}.md"
    path.write_text(prompt)
    return f"Read your full instructions at {path} and respond to the Telegram messages described there."


def render_command(template: str, *, prompt: str, model: str, workspace: str) -> list[str]:
    """Split the template first, then substitute: the prompt stays one argv entry."""
    subs = {"{prompt}": prompt, "{model}": model, "{workspace}": workspace}
    out = []
    for tok in shlex.split(template):
        for k, v in subs.items():
            tok = tok.replace(k, v)
        out.append(os.path.expanduser(tok) if tok.startswith("~") else tok)
    return out


def classify_error(output: str, backend: dict) -> str | None:
    tail = output[-4000:]
    for kind, key in (("auth", "auth_patterns"), ("rate_limit", "rate_limit_patterns")):
        if any(re.search(p, tail, re.I) for p in backend.get(key, [])):
            return kind
    return None


# ---------------------------------------------------------------------------
# Runtime
# ---------------------------------------------------------------------------


@dataclass
class Paths:
    state: Path
    suffix: str

    def __post_init__(self):
        config.private_dir(self.state)

    def __getattr__(self, name: str) -> Path:
        files = {"heartbeat": "heartbeat", "handoff": "handoff.md", "restart": "restart",
                 "pid": "agent.pid", "prompts": "prompts"}
        if name in files:
            return self.state / f"manager{self.suffix}_{files[name]}"
        raise AttributeError(name)


class ManagerLoop:
    def __init__(self, cfg: dict, backup: bool = False, bridge: Bridge | None = None):
        config.load_dotenv()
        self.cfg = cfg
        self.backup = backup
        m = cfg.get("manager", {})
        url = config.bridge_url(backup, cfg)
        self.bridge_url = url
        self.bridge = bridge or Bridge(url)
        self.paths = Paths(config.path("state_dir", "state", cfg), "_backup" if backup else "")
        self.workspace = config.path("workspace", cfg=cfg)
        self.backend_name = m.get("backend", "claude")
        self.backend = cfg["backends"][self.backend_name]
        self.model = m.get("model", "opus")
        self.tag = f"{self.backend_name}:{self.model}"
        self.poll = float(m.get("poll_interval_s", 5))
        self.timeout = float(m.get("agent_timeout_s", 3600))
        self.threshold = int(m.get("pointer_threshold", 2048))
        self.nudges = list(m.get("nudges", []))
        self.max_invocations = int(m.get("max_invocations_before_restart", 0))
        self.system_prompt = config.resolve_path(m.get("prompt_file", "core/prompts/manager_prompt.md"))
        self.cycle = Cycle(int(m.get("cycle_messages", 8)))
        self.system_tag = "System-Backup" if backup else "System"
        sfx = "_BACKUP" if backup else ""
        channels = {} if backup else {
            int(v): label for label, v in (("group", os.environ.get("TELEGRAM_GROUP_CHAT_ID")),
                                           ("channel", os.environ.get("TELEGRAM_CHANNEL_CHAT_ID"))) if v}
        self.chats = Chats(int(os.environ.get(f"TELEGRAM_CHAT_ID{sfx}", "0")), channels,
                           config.get("bot.username", "your_bot", cfg),
                           config.get("coordination.sign_as", "", cfg))
        self.channel_filter = None
        if self.chats.channels:
            # multi-bot channel: use the harness filter with its per-process loop guard
            from harnesses.coordination_channel import channel as coord

            settings = coord.Settings.from_config(cfg)
            guard = coord.LoopGuard(settings)
            self.channel_filter = lambda msgs: coord.actionable(msgs, settings, guard, log=log)
        self.stream_log = config.path("log_dir", "logs", cfg) / f"manager{self.paths.suffix}_stream.log"
        self.paused_until = 0.0
        self.invocations = 0

    # -- context -------------------------------------------------------------

    def running_agents(self) -> str:
        prefix = config.get("deploy.session_prefix", "agt", self.cfg)
        try:
            out = subprocess.run(["tmux", "ls", "-F", "#{session_name} #{session_created}"],
                                 capture_output=True, text=True, timeout=10).stdout
        except Exception:
            return "(tmux unavailable)"
        rows = [line for line in out.splitlines() if line.startswith(f"{prefix}-")]
        return "\n".join(rows) or "(none)"

    def context(self) -> str:
        handoff = self.paths.handoff.read_text() if self.paths.handoff.exists() else "(none)"
        recent = drop_noise(self.bridge.recent(40))
        slim = [{k: m.get(k) for k in ("message_id", "sender_name", "content", "timestamp")} for m in recent]
        return (f"## Handoff from previous window\n{handoff}\n\n"
                f"## Recent chat (newest first)\n{json.dumps(slim, ensure_ascii=False)}\n\n"
                f"## Running agents\n{self.running_agents()}\n\n"
                f"## Paths\n- handoff: {self.paths.handoff}\n- restart sentinel: {self.paths.restart}")

    def semantic_context(self, msgs: list[dict]) -> str:
        """Optional module. Runs out-of-process with a hard timeout and its own
        process group: a slow embedder must never stall or bloat the loop."""
        if not config.get("semantic_retrieval.enabled", False, self.cfg):
            return ""
        cmd = ["uv", "run", "--extra", "semantic", "python", "-m", "optional.semantic_retrieval.semantic", "inject"]
        tree = Tree()
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, cwd=config.REPO_ROOT, start_new_session=True, env=tree.env())
        tree.began(proc.pid)
        try:
            out, _ = proc.communicate(json.dumps(msgs), timeout=20)
            tree.close()
            return out.strip()
        except Exception as e:
            # `timeout` on `uv run` alone orphans the real python child; end all of it
            self.kill(proc, tree)
            log.warning(f"semantic context skipped: {e}")
            return ""

    # -- agent invocation ------------------------------------------------------

    STOP_CHECK_S = 3.0

    def run_agent(self, mode: str, prompt: str, after_id: int = 0) -> tuple[int, str]:
        """Run the CLI to completion, a /stop, or the timeout. `after_id` is the highest row
        id in the batch being handled: /stop is looked for only among newer messages, so a
        full batch of older ones can't hide it."""
        cmd = render_command(self.backend[mode], prompt=pointer_prompt(prompt, self.threshold, self.paths.prompts),
                             model=self.model, workspace=str(self.workspace))
        self.bridge.set_tag(self.tag)
        config.private_dir(self.stream_log.parent)
        log.info(f"invoke {self.tag} mode={mode} cycle={self.cycle.pos + 1}/{self.cycle.size}")
        with open(self.stream_log, "w") as out:
            # /stop and timeouts reach everything the CLI has started, see agents/process.py
            tree = Tree()
            proc = subprocess.Popen(cmd, cwd=self.workspace, stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=True, env=tree.env({**os.environ, "TELEGRAM_BRIDGE_URL": self.bridge_url}))
            tree.began(proc.pid)
            self.paths.pid.write_text(str(proc.pid))
            try:
                start = time.monotonic()
                next_stop_check = start + self.STOP_CHECK_S
                while proc.poll() is None:
                    # heartbeat from the waiting thread: a hung loop goes stale, a busy agent doesn't
                    self.beat()
                    time.sleep(0.5)
                    now = time.monotonic()
                    if now >= next_stop_check:
                        next_stop_check = now + self.STOP_CHECK_S
                        if ids := stop_requested(self.bridge.pending(50, after_id=after_id)):
                            self.kill(proc, tree)
                            self.bridge.mark(ids)
                            self.bridge.notify(f"[{self.system_tag}] Stopped. Send a message to continue.")
                            return 130, ""
                    if self.timeout and now - start > self.timeout:
                        self.kill(proc, tree)
                        self.bridge.notify(f"[{self.system_tag}] Agent timed out after {self.timeout:.0f}s.")
                        return 124, ""
            finally:
                tree.close()
                self.paths.pid.unlink(missing_ok=True)
        return proc.returncode, self.stream_log.read_text(errors="replace")

    @staticmethod
    def kill(proc: subprocess.Popen, tree: Tree) -> None:
        if not tree.end():
            log.warning("something the agent started could not be ended")
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def handle_failure(self, code: int, output: str) -> None:
        kind = classify_error(output, self.backend)
        if kind == "auth":
            self.paused_until = time.time() + 300
            self.bridge.notify(f"[{self.system_tag}] {self.backend_name} auth error. Re-login; paused 5 min.")
        elif kind == "rate_limit":
            self.paused_until = time.time() + 300
            self.bridge.notify(f"[{self.system_tag}] {self.tag} rate limited. Paused 5 min; "
                               f"the backup bot still answers.")
        else:
            self.bridge.notify(f"[{self.system_tag}] Agent error (exit {code}). Next message starts a fresh session.")
        log.warning(f"agent failed exit={code} kind={kind}")

    # -- main loop -------------------------------------------------------------

    def beat(self) -> None:
        """Touched from the main loop and the run_agent wait loop, never from a side
        thread: if the loop itself hangs, the heartbeat goes stale and the watchdog acts."""
        self.paths.heartbeat.touch()

    def restart(self, reason: str) -> None:
        log.info(f"restarting: {reason}")
        os.execv(sys.executable, [sys.executable, "-m", "core.manager_loop"] + (["--backup"] if self.backup else []))

    def tick(self) -> bool:
        """One poll. Returns True if the agent was invoked."""
        pending = self.bridge.pending()
        if not pending:
            return False
        row_ids = [m["id"] for m in pending]
        actionable = (self.channel_filter or (lambda m: filter_actionable(m, self.chats)))(pending)
        # a /stop with no agent running has nothing to stop: consume it, don't invoke on it
        actionable = [m for m in actionable if not is_stop(m)]
        if not actionable:
            self.bridge.mark(row_ids)
            return False
        attach_reply_context(actionable, self.bridge.message)
        mode = self.cycle.mode
        context = ""
        if mode == "first":
            context = "\n\n".join(filter(None, [self.context(), self.semantic_context(actionable)]))
        prompt = build_prompt(
            mode, actionable,
            system=self.system_prompt.read_text() if mode == "first" else "",
            context=context,
            nudges=self.nudges, cycle_note=cycle_nudge(self.cycle, self.paths.handoff))
        code, output = self.run_agent(mode, prompt, after_id=max(row_ids))
        self.bridge.mark(row_ids)  # after the run: a crash mid-run re-delivers the messages
        if code not in (0, 130):
            self.handle_failure(code, output)
        self.cycle.advance(code == 0)
        self.invocations += 1
        return True

    def run(self) -> None:
        self.beat()
        self.paths.restart.unlink(missing_ok=True)
        self.bridge.set_tag(self.tag)
        self.bridge.notify(f"[{self.system_tag}] Manager loop live ({self.tag}, {self.cycle.size}-message windows).")
        log.info(f"loop up: bridge={self.bridge_url} workspace={self.workspace}")
        while True:
            self.beat()
            # checked between invocations only: the agent usually writes the sentinel
            # itself mid-run, and killing it there would lose its reply
            if self.paths.restart.exists():
                self.paths.restart.unlink()
                self.restart("restart sentinel")
            if time.time() >= self.paused_until:
                self.tick()
            if self.max_invocations and self.invocations >= self.max_invocations:
                self.restart(f"{self.invocations} invocations")
            time.sleep(self.poll)


def main() -> None:
    os.umask(0o077)  # prompt files and stream logs carry chat history
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backup", action="store_true")
    ap.add_argument("--once", action="store_true", help="process one poll and exit (smoke test)")
    args = ap.parse_args()
    loop = ManagerLoop(config.load(), backup=args.backup)
    if args.once:
        loop.tick()
    else:
        loop.run()


if __name__ == "__main__":
    main()
