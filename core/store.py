"""SQLite message store for the bridge.

Every message the bot sees or sends is a row. The manager loop consumes rows
with addressed=0 and is_from_bot=0 (a queue), then marks them addressed.
Reply-to lookups (`around`, `replies`) are what let an agent recover the
context of a message the user swipe-replied to.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from core.config import private_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id          INTEGER NOT NULL,
    chat_id             INTEGER NOT NULL,
    sender_name         TEXT,
    sender_id           INTEGER,
    content             TEXT,
    timestamp           TEXT NOT NULL,
    is_from_bot         INTEGER DEFAULT 0,
    reply_to_message_id INTEGER,
    addressed           INTEGER DEFAULT 0,
    file_path           TEXT,
    file_name           TEXT,
    file_type           TEXT,
    file_size           INTEGER,
    UNIQUE(message_id, chat_id)
);
CREATE INDEX IF NOT EXISTS idx_reply_to ON messages(reply_to_message_id);
CREATE INDEX IF NOT EXISTS idx_pending ON messages(addressed, is_from_bot);
"""


def sender_of(msg: dict) -> tuple[str, int | None]:
    """Display name and id. channel_post updates have no `from`; use the chat title."""
    sender = msg.get("from") or {}
    if sender:
        name = f"{sender.get('first_name', '')} {sender.get('last_name', '')}".strip()
        return name, sender.get("id")
    chat = msg.get("chat", {})
    return chat.get("title", "Channel"), chat.get("id")


class MessageStore:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            private_dir(Path(path).parent)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def _rows(self, sql: str, params: tuple | list = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    def store(self, msg: dict, is_from_bot: bool = False, file: dict | None = None) -> None:
        """Persist a Telegram message dict. Bot messages are stored pre-addressed."""
        name, sender_id = sender_of(msg)
        ts = datetime.fromtimestamp(msg.get("date", 0), tz=timezone.utc).isoformat()
        file = file or {}
        with self._lock:
            self.db.execute(
                """INSERT OR IGNORE INTO messages
                   (message_id, chat_id, sender_name, sender_id, content, timestamp,
                    is_from_bot, reply_to_message_id, addressed,
                    file_path, file_name, file_type, file_size)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    msg.get("message_id"),
                    msg.get("chat", {}).get("id"),
                    name,
                    sender_id,
                    msg.get("text") or msg.get("caption") or "",
                    ts,
                    int(is_from_bot),
                    (msg.get("reply_to_message") or {}).get("message_id"),
                    int(is_from_bot),
                    file.get("file_path"),
                    file.get("file_name"),
                    file.get("file_type"),
                    file.get("file_size"),
                ),
            )
            self.db.commit()

    def pending(self, limit: int = 50, after_id: int = 0) -> list[dict]:
        """Oldest unaddressed user rows; `after_id` skips rows up to that id (the loop uses
        it to see messages that arrived after the batch it is working on)."""
        return self._rows(
            "SELECT * FROM messages WHERE addressed=0 AND is_from_bot=0 AND id>? ORDER BY id ASC LIMIT ?",
            (after_id, limit),
        )

    def mark_addressed(self, row_ids: list[int]) -> int:
        if not row_ids:
            return 0
        marks = ",".join("?" * len(row_ids))
        with self._lock:
            cur = self.db.execute(f"UPDATE messages SET addressed=1 WHERE id IN ({marks})", row_ids)
            self.db.commit()
            return cur.rowcount

    def recent(
        self,
        limit: int = 20,
        after: str | None = None,
        is_from_bot: int | None = None,
        message_id: int | None = None,
        chat_id: int | None = None,
    ) -> list[dict]:
        sql, params = "SELECT * FROM messages WHERE 1=1", []
        if after:
            sql += " AND timestamp > ?"
            params.append(after)
        if is_from_bot is not None:
            sql += " AND is_from_bot = ?"
            params.append(is_from_bot)
        if message_id is not None:
            sql += " AND message_id = ?"
            params.append(message_id)
        if chat_id is not None:
            sql += " AND chat_id = ?"
            params.append(chat_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return self._rows(sql, params)

    def get(self, message_id: int, chat_id: int | None = None) -> dict | None:
        sql, params = "SELECT * FROM messages WHERE message_id=?", [message_id]
        if chat_id is not None:
            sql += " AND chat_id=?"
            params.append(chat_id)
        rows = self._rows(sql + " LIMIT 1", params)
        return rows[0] if rows else None

    def replies(self, message_id: int, chat_id: int | None = None) -> list[dict]:
        sql, params = "SELECT * FROM messages WHERE reply_to_message_id=?", [message_id]
        if chat_id is not None:
            sql += " AND chat_id=?"
            params.append(chat_id)
        return self._rows(sql + " ORDER BY id ASC", params)

    def around(self, message_id: int, window: int = 5, chat_id: int | None = None) -> list[dict]:
        """`window` rows before and after a message, in the same chat. Message ids are
        per chat in Telegram, so pass chat_id when more than one chat is stored."""
        target = self.get(message_id, chat_id)
        if not target:
            return []
        before = self._rows(
            "SELECT * FROM messages WHERE chat_id=? AND id<? ORDER BY id DESC LIMIT ?",
            (target["chat_id"], target["id"], window),
        )
        after = self._rows(
            "SELECT * FROM messages WHERE chat_id=? AND id>? ORDER BY id ASC LIMIT ?",
            (target["chat_id"], target["id"], window),
        )
        return list(reversed(before)) + [target] + after

    def downloads(self, limit: int = 20, file_type: str | None = None) -> list[dict]:
        sql, params = "SELECT * FROM messages WHERE file_path IS NOT NULL", []
        if file_type:
            sql += " AND file_type=?"
            params.append(file_type)
        return self._rows(sql + " ORDER BY id DESC LIMIT ?", params + [limit])
