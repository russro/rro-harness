"""Telegram MCP server: a thin stdio wrapper over the bridge HTTP API.

Each agent session spawns its own copy; all of them share one bridge.
Register it with your CLI (see adapters/README.md), e.g. for Claude Code:

    claude mcp add telegram -s user -- uv run --directory /path/to/rro-harness \
        python -m core.mcp_server
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP


class BridgeClient:
    def __init__(self, url: str | None = None, transport: httpx.BaseTransport | None = None):
        self.url = (url or os.environ.get("TELEGRAM_BRIDGE_URL", "http://127.0.0.1:8443")).rstrip("/")
        self.transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=self.url, timeout=15, transport=self.transport)

    def get(self, path: str, **params: Any) -> Any:
        with self._client() as c:
            r = c.get(path, params={k: v for k, v in params.items() if v is not None})
            r.raise_for_status()
            return r.json()

    def post(self, path: str, payload: dict) -> Any:
        with self._client() as c:
            r = c.post(path, json={k: v for k, v in payload.items() if v is not None})
            r.raise_for_status()
            return r.json()


def build_server(bridge: BridgeClient | None = None) -> FastMCP:
    bridge = bridge or BridgeClient()
    mcp = FastMCP("telegram")

    @mcp.tool()
    def send_message(message: str, chat_id: str | None = None, reply_to_message_id: int | None = None) -> dict:
        """Send a Telegram message to the user. Returns message_id (keep it to check replies).

        Args:
            message: Text. Subagents prefix with their tag, e.g. "[dev — my-project] done".
            chat_id: Optional target chat (default: personal chat). Use the
                     message's _reply_chat_id to answer in a channel.
            reply_to_message_id: Optional message to thread the reply under.
        """
        return bridge.post("/api/send", {"message": message, "chat_id": chat_id,
                                         "reply_to_message_id": reply_to_message_id})

    @mcp.tool()
    def notify_user(message: str, chat_id: str | None = None) -> dict:
        """Fire-and-forget status notification (same transport as send_message)."""
        return bridge.post("/api/send", {"message": message, "chat_id": chat_id})

    @mcp.tool()
    def send_file(file_path: str, caption: str | None = None, chat_id: str | None = None) -> dict:
        """Send a file. Images (.png/.jpg/.gif/.webp) go as photos, the rest as documents.

        Args:
            file_path: Absolute path on the bridge host.
            caption: Optional caption.
            chat_id: Optional target chat.
        """
        return bridge.post("/api/send_file", {"file_path": file_path, "caption": caption, "chat_id": chat_id})

    @mcp.tool()
    def get_replies_to_message(message_id: int) -> list[dict]:
        """Messages the user swipe-replied to `message_id` with."""
        return bridge.get(f"/api/replies/{message_id}")

    @mcp.tool()
    def get_message_context(message_id: int, window: int = 5) -> list[dict]:
        """`window` messages before and after `message_id` in the same chat.

        Call this whenever an incoming message has reply_to_message_id set: the
        user is pointing at an earlier message and expects you to know what it said.
        """
        return bridge.get(f"/api/messages/around/{message_id}", window=window)

    @mcp.tool()
    def list_messages(after: str | None = None, limit: int = 20, message_id: int | None = None) -> list[dict]:
        """Recent messages, newest first. `after` is an ISO-8601 timestamp."""
        return bridge.get("/api/messages", after=after, limit=limit, message_id=message_id)

    @mcp.tool()
    def list_downloads(limit: int = 20, file_type: str | None = None) -> list[dict]:
        """Files the user sent (document/photo/video/audio/voice) with local file_path."""
        return bridge.get("/api/downloads", limit=limit, file_type=file_type)

    return mcp


if __name__ == "__main__":
    build_server().run(transport="stdio")
