"""Block until a peer replies in the coordination channel. Race-free.

Take a cursor (the bridge DB row id, which only grows) BEFORE you post, then wait for
rows newer than it. A reply that lands between your post and the start of the wait is
still caught. Waiting on "messages after <now>" loses it.

    CUR=$(uv run python -m harnesses.coordination_channel.comms_wait cursor)
    curl ... /api/send -d '{"chat_id": "...", "message": "🤖 @your_bot: @other_bot can you ..."}'
    uv run python -m harnesses.coordination_channel.comms_wait wait "$CUR" --from-peer other_bot --timeout 600

Prints matching rows as JSON lines; exit 0 on a match, 1 on timeout.
"""

from __future__ import annotations

import argparse
import json
import os
import time

import httpx

from core import config
from harnesses.coordination_channel.channel import signer

FIELDS = ("id", "message_id", "chat_id", "sender_name", "timestamp", "content")


def bridge_url() -> str:
    return os.environ.get("TELEGRAM_BRIDGE_URL") or f"http://127.0.0.1:{config.get('bridge.port', 8443)}"


def fetch(limit: int, url: str | None = None) -> list[dict]:
    r = httpx.get(f"{url or bridge_url()}/api/messages", params={"limit": limit}, timeout=10)
    r.raise_for_status()
    return r.json()


def cursor(rows: list[dict]) -> int:
    return max((r["id"] for r in rows), default=0)


def match(m: dict, cur: int, chat_id: str | None = None, from_peer: str | None = None,
          contains: str | None = None, prefix: str | None = None) -> bool:
    if m["id"] <= cur:
        return False
    if chat_id and str(m.get("chat_id")) != str(chat_id):
        return False
    content = m.get("content") or ""
    if from_peer and signer(content) != from_peer.lstrip("@").lower():
        return False
    if contains and contains.lower() not in content.lower():
        return False
    # Prefix match on an unclosed tag: the bridge may insert " | backend:model" before the "]".
    return prefix is None or content.lstrip().startswith(prefix)


def wait(cur: int, timeout: float, interval: float, fetch_fn=fetch, sleep=time.sleep,
         clock=time.monotonic, **crit) -> list[dict]:
    deadline = clock() + timeout
    while True:
        try:
            hits = [m for m in fetch_fn(200) if match(m, cur, **crit)]
        except httpx.HTTPError:
            hits = []  # bridge restarting: keep waiting until the deadline
        if hits:
            return sorted(hits, key=lambda m: m["id"])
        if clock() >= deadline:
            return []
        sleep(interval)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("cursor", help="print the current max bridge row id")
    w = sub.add_parser("wait", help="wait for rows with id > CURSOR")
    w.add_argument("cursor", type=int)
    w.add_argument("--chat-id", default=os.environ.get("TELEGRAM_CHANNEL_CHAT_ID") or None)
    w.add_argument("--from-peer", help="post must be signed by this handle")
    w.add_argument("--contains", help="case-insensitive substring")
    w.add_argument("--prefix", help="content must start with this (leave tags unclosed)")
    w.add_argument("--timeout", type=float, default=600)
    w.add_argument("--interval", type=float, default=10)
    a = ap.parse_args(argv)

    from core.log import setup
    log = setup("comms_wait")
    if a.cmd == "cursor":
        print(cursor(fetch(1)))
        return 0
    hits = wait(a.cursor, a.timeout, a.interval, chat_id=a.chat_id, from_peer=a.from_peer,
                contains=a.contains, prefix=a.prefix)
    for m in hits:
        print(json.dumps({k: m.get(k) for k in FIELDS}, ensure_ascii=False))
    if not hits:
        log.warning(f"timeout after {a.timeout}s, nothing past cursor {a.cursor}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
