"""Filter and sign messages for a Telegram channel shared by several manager bots.

Each bot runs its own bridge + manager loop on its own machine and sees every post in
the channel. Channel posts carry no `from`, so the bridge cannot tell a peer bot's post
from a human's. These rules keep the bots from waking on traffic not meant for them
and from talking to each other forever:

  1. own post        content starts with our `sign_as`            → drop
  2. not addressed   no @<our handle> outside the signature       → drop
  3. loop guard      `max_bot_turns` bot-signed posts in a row,
                     or > `per_peer_max_replies` from one peer in
                     `window_s`                                   → drop + log
  4. quick ack       only in the personal chat, never in the channel

The manager loop calls `actionable()` on new bridge rows; the agent calls `sign()`
(or follows the prompt snippet in README.md) when it posts.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from core import config

SIG_RE = re.compile(r"^\W*@(?P<handle>[A-Za-z0-9_]{3,})\s*:")


@dataclass
class Settings:
    username: str                      # our handle, no "@"
    sign_as: str                       # e.g. "🤖 @your_bot"
    personal_chat_id: str = ""
    channel_chat_ids: tuple[str, ...] = ()
    peers: tuple[str, ...] = ()        # peer bot handles, no "@"
    max_bot_turns: int = 6
    per_peer_max_replies: int = 5
    window_s: float = 600
    quick_ack_in_channel: bool = False

    @classmethod
    def from_config(cls, cfg: dict | None = None) -> "Settings":
        import os
        c = config.get("coordination", {}, cfg) or {}
        username = config.get("bot.username", "", cfg)
        chans = [os.environ.get(k, "") for k in ("TELEGRAM_CHANNEL_CHAT_ID", "TELEGRAM_GROUP_CHAT_ID")]
        return cls(
            username=username,
            sign_as=c.get("sign_as") or f"@{username}",
            personal_chat_id=os.environ.get("TELEGRAM_CHAT_ID", ""),
            channel_chat_ids=tuple(x for x in chans if x),
            peers=tuple(p["handle"].lstrip("@") for p in c.get("peers", []) if p.get("handle")),
            max_bot_turns=int(c.get("max_bot_turns", cls.max_bot_turns)),
            per_peer_max_replies=int(c.get("per_peer_max_replies", cls.per_peer_max_replies)),
            window_s=float(c.get("window_s", cls.window_s)),
            quick_ack_in_channel=bool(c.get("quick_ack_in_channel", False)),
        )


def signer(content: str) -> str | None:
    """Handle in a leading signature like '🏠 @peer_bot: ...', lowercased, else None."""
    m = SIG_RE.match(content or "")
    return m.group("handle").lower() if m else None


def strip_signature(content: str) -> str:
    return SIG_RE.sub("", content or "", count=1)


def mentions(content: str, handle: str) -> bool:
    """@handle as a whole token, case-insensitive. '@your_bot' must not match '@your_bot_backup'."""
    return re.search(rf"@{re.escape(handle)}(?![A-Za-z0-9_])", content or "", re.I) is not None


def is_own(content: str, s: Settings) -> bool:
    c = (content or "").lstrip()
    return c.startswith(s.sign_as.strip()) or signer(c) == s.username.lower()


@dataclass
class LoopGuard:
    """Remembers recent channel traffic. One instance per manager loop process."""
    s: Settings
    history: dict[str, list[tuple[float, str | None]]] = field(default_factory=dict)  # chat → (ts, bot signer)
    replies: dict[str, list[float]] = field(default_factory=dict)                      # peer → ts we acted on it

    def observe(self, chat: str, content: str, now: float) -> None:
        """Record every channel post (ours, peers', humans'), addressed to us or not."""
        who = signer(content)
        bot = who if who in {*map(str.lower, self.s.peers), self.s.username.lower()} else None
        self.history.setdefault(chat, []).append((now, bot))
        del self.history[chat][:-50]

    def bot_streak(self, chat: str) -> int:
        n = 0
        for _, bot in reversed(self.history.get(chat, [])):
            if bot is None:
                break
            n += 1
        return n

    def allow(self, chat: str, peer: str | None, now: float) -> tuple[bool, str]:
        if peer is None:  # a human: always allowed, resets nothing here (observe already did)
            return True, ""
        if self.bot_streak(chat) >= self.s.max_bot_turns:
            return False, f"{self.bot_streak(chat)} bot posts in a row, waiting for a human"
        recent = [t for t in self.replies.get(peer, []) if now - t < self.s.window_s]
        if len(recent) >= self.s.per_peer_max_replies:
            return False, f"{len(recent)} replies to @{peer} in {self.s.window_s:.0f}s"
        recent.append(now)
        self.replies[peer] = recent
        return True, ""


def actionable(msgs: list[dict], s: Settings, guard: LoopGuard, now: float | None = None,
               log=None) -> list[dict]:
    """Bridge rows (oldest first) → rows the manager should handle, annotated with
    `_source`, `_reply_chat_id`, `_quick_ack`."""
    now = time.time() if now is None else now
    out = []
    for m in msgs:
        chat, content = str(m.get("chat_id")), m.get("content") or ""
        if chat == s.personal_chat_id:
            if not m.get("is_from_bot"):
                out.append({**m, "_source": "personal", "_reply_chat_id": chat, "_quick_ack": True})
            continue
        if chat not in s.channel_chat_ids:
            continue
        guard.observe(chat, content, now)
        if m.get("is_from_bot") or is_own(content, s):
            continue
        if not mentions(strip_signature(content), s.username):
            continue
        peer = signer(content)
        ok, why = guard.allow(chat, peer, now)
        if not ok:
            if log:
                log.warning(f"loop guard dropped msg {m.get('id')} from @{peer}: {why}")
            continue
        out.append({**m, "_source": f"channel:{chat}", "_reply_chat_id": chat, "_from_peer": peer,
                    "_quick_ack": s.quick_ack_in_channel})
    return out


def sign(text: str, s: Settings, to: str | list[str] | None = None) -> str:
    """'🤖 @your_bot: @peer text'. Always name the recipient; peers only wake on a mention."""
    to = [to] if isinstance(to, str) else (to or [])
    tags = " ".join(f"@{h.lstrip('@')}" for h in to)
    return f"{s.sign_as}: {tags + ' ' if tags else ''}{text}"
