"""Telegram bridge: one process owns the bot token, everything else talks HTTP.

    agent CLI → MCP server (stdio) → bridge (HTTP) → Telegram Bot API
    manager loop ──────────────────→ bridge (HTTP)

The bridge long-polls Telegram, stores every message in SQLite, and exposes a
small HTTP API. Only one process may call getUpdates per token, so agents never
talk to Telegram directly.

Run:  uv run python -m core.bridge            (primary)
      uv run python -m core.bridge --backup   (backup bot, separate port + DB)
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

from core import config
from core.log import setup as log_setup
from core.store import MessageStore, sender_of

log = log_setup("bridge")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
POLL_TIMEOUT = 25


@dataclass
class Settings:
    token: str
    chat_id: str
    extra_chat_ids: list[str] = field(default_factory=list)  # group / coordination channel
    port: int = 8443
    host: str = "127.0.0.1"
    db: Path = Path("data/bridge/messages.db")
    download_dir: Path = Path("data/bridge/downloads")
    relay_url: str = ""
    display_name: str = "Manager"
    dedup_window_s: float = 10.0
    skip_tag_prefixes: tuple[str, ...] = ("System",)

    @property
    def allowed_chat_ids(self) -> set[int]:
        return {int(c) for c in [self.chat_id, *self.extra_chat_ids] if c}

    @classmethod
    def from_config(cls, backup: bool = False) -> "Settings":
        config.load_dotenv()
        cfg = config.load()
        sfx = "_BACKUP" if backup else ""
        token = os.environ.get(f"TELEGRAM_TOKEN{sfx}", "")
        chat = os.environ.get(f"TELEGRAM_CHAT_ID{sfx}", "")
        if not token or not chat:
            raise SystemExit(f"TELEGRAM_TOKEN{sfx} and TELEGRAM_CHAT_ID{sfx} must be set (.env)")
        section = "backup" if backup else "bridge"
        extra = [] if backup else [
            os.environ.get("TELEGRAM_GROUP_CHAT_ID", ""),
            os.environ.get("TELEGRAM_CHANNEL_CHAT_ID", ""),
        ]
        return cls(
            token=token,
            chat_id=chat,
            extra_chat_ids=[c for c in extra if c],
            port=int(config.get(f"{section}.port", 8444 if backup else 8443, cfg)),
            host=config.get("bridge.host", "127.0.0.1", cfg),
            db=config.path(f"{section}.db", cfg=cfg),
            download_dir=config.path("bridge.download_dir", cfg=cfg),
            relay_url=config.get("bridge.relay_url", "", cfg) or "",
            display_name=config.get(
                "backup.display_name" if backup else "bot.display_name", "Manager", cfg
            ),
            dedup_window_s=float(config.get("bridge.dedup_window_s", 10, cfg)),
            skip_tag_prefixes=("System", "System-Backup"),
        )


# ---------------------------------------------------------------------------
# Tag injection: the loop registers "claude:opus" etc.; /api/send stamps it.
# Agents can't be trusted to remember which backend they run on.
# ---------------------------------------------------------------------------

_BRACKET_RE = re.compile(r"^\[([^\]\|]+?)(?:\s*\|[^\]]*?)?\]\s*")


class Tagger:
    def __init__(self, display_name: str, skip: tuple[str, ...] = ("System",)):
        self.display_name = display_name
        self.skip = set(skip)
        self.default = ""
        self.by_name: dict[str, str] = {}

    def apply(self, text: str) -> str:
        """[Name] msg → [Name | tag] msg; untagged → [display_name | tag] msg."""
        m = _BRACKET_RE.match(text)
        if m:
            name = m.group(1).strip()
            if name in self.skip:
                return text
            tag = self.by_name.get(name, self.default)
            return f"[{name} | {tag}] {text[m.end():]}" if tag else text
        return f"[{self.display_name} | {self.default}] {text}" if self.default else text


class Dedup:
    """Agents retry tool calls; identical sends within the window return the cached result."""

    def __init__(self, window_s: float):
        self.window = window_s
        self.cache: dict[str, tuple[float, dict]] = {}

    def _key(self, text: str, chat_id: str | None) -> str:
        return hashlib.sha256(f"{chat_id}|{text}".encode()).hexdigest()

    def get(self, text: str, chat_id: str | None) -> dict | None:
        now = time.monotonic()
        self.cache = {k: v for k, v in self.cache.items() if now - v[0] < 3 * self.window}
        hit = self.cache.get(self._key(text, chat_id))
        return hit[1] if hit and now - hit[0] < self.window else None

    def put(self, text: str, chat_id: str | None, result: dict) -> None:
        self.cache[self._key(text, chat_id)] = (time.monotonic(), result)


# ---------------------------------------------------------------------------
# Telegram Bot API client (swap for a fake in tests)
# ---------------------------------------------------------------------------


class TelegramAPI:
    def __init__(self, token: str, relay_url: str = ""):
        base = (relay_url.rstrip("/") if relay_url else "https://api.telegram.org")
        self.api = f"{base}/bot{token}"
        self.file_api = f"{base}/file/bot{token}"
        self.http = httpx.AsyncClient()

    async def close(self) -> None:
        await self.http.aclose()

    async def _call(self, method: str, timeout: float = 15, **kw) -> dict | list | None:
        try:
            resp = await self.http.post(f"{self.api}/{method}", timeout=timeout, **kw)
            data = resp.json()
        except Exception as e:  # relays return HTML error pages / empty bodies under load
            log.warning(f"{method} failed: {type(e).__name__}: {e}")
            return None
        if not data.get("ok"):
            log.warning(f"{method} not ok: {str(data)[:200]}")
            return None
        return data.get("result")

    async def get_me(self) -> dict:
        return await self._call("getMe") or {}

    async def get_updates(self, offset: int | None) -> list[dict]:
        payload = {"timeout": POLL_TIMEOUT, "allowed_updates": ["message", "channel_post"]}
        if offset is not None:
            payload["offset"] = offset
        result = await self._call("getUpdates", timeout=POLL_TIMEOUT + 10, json=payload)
        if result is None:
            await asyncio.sleep(2)  # back off on transport errors
        return result or []

    async def send_message(self, chat_id: str, text: str, reply_to: int | None = None):
        payload: dict = {"chat_id": chat_id, "text": text}
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to}
        return await self._call("sendMessage", json=payload)

    async def send_file(self, chat_id: str, path: Path, caption: str | None = None):
        is_image = path.suffix.lower() in IMAGE_EXTS
        method, field_name = ("sendPhoto", "photo") if is_image else ("sendDocument", "document")
        data = {"chat_id": chat_id, **({"caption": caption} if caption else {})}
        with open(path, "rb") as f:
            return await self._call(method, timeout=60, data=data, files={field_name: (path.name, f)})

    async def edit_message(self, chat_id: str, message_id: int, text: str):
        return await self._call(
            "editMessageText", json={"chat_id": chat_id, "message_id": message_id, "text": text}
        )

    async def delete_message(self, chat_id: str, message_id: int):
        return await self._call("deleteMessage", json={"chat_id": chat_id, "message_id": message_id})

    async def download(self, file_id: str, dest: Path) -> bool:
        info = await self._call("getFile", json={"file_id": file_id})
        if not info:
            return False
        try:
            resp = await self.http.get(f"{self.file_api}/{info['file_path']}", timeout=120)
            resp.raise_for_status()
        except Exception as e:
            log.error(f"download failed: {e}")
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(resp.content)
        return True


def file_info(msg: dict) -> tuple[str, str, str, int] | None:
    """(file_id, file_name, file_type, size) for any attachment, else None."""
    if doc := msg.get("document"):
        return doc["file_id"], doc.get("file_name", "document"), "document", doc.get("file_size", 0)
    if photos := msg.get("photo"):
        p = max(photos, key=lambda x: x.get("file_size", 0))
        return p["file_id"], f"photo_{p['file_id'][:8]}.jpg", "photo", p.get("file_size", 0)
    for kind, default in (("video", "video.mp4"), ("audio", "audio"), ("voice", "voice.ogg")):
        if f := msg.get(kind):
            return f["file_id"], f.get("file_name", default), kind, f.get("file_size", 0)
    return None


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------


class SendRequest(BaseModel):
    message: str
    chat_id: str | None = None
    reply_to_message_id: int | None = None
    # wake=True stores the sent message as unaddressed so the manager loop is
    # invoked on it. Lets subagents / remote jobs hand results back to the manager.
    wake: bool = False


class SendFileRequest(BaseModel):
    file_path: str
    caption: str | None = None
    chat_id: str | None = None


class TagRequest(BaseModel):
    tag: str
    name: str | None = None


class EditRequest(BaseModel):
    chat_id: str
    message_id: int
    text: str


class DeleteRequest(BaseModel):
    chat_id: str
    message_id: int


class MarkRequest(BaseModel):
    message_ids: list[int]


def create_app(settings: Settings, tg=None, store: MessageStore | None = None, poll: bool = True):
    """Build the FastAPI app. Tests pass a fake `tg` and poll=False."""
    store = store or MessageStore(settings.db)
    tagger = Tagger(settings.display_name, settings.skip_tag_prefixes)
    dedup = Dedup(settings.dedup_window_s)
    state: dict = {"tg": tg, "bot_id": None}

    async def handle_update(upd: dict) -> None:
        msg = upd.get("message") or upd.get("channel_post")
        if not msg:
            return
        chat_id = msg.get("chat", {}).get("id")
        if chat_id not in settings.allowed_chat_ids:
            log.warning(f"ignoring message from unknown chat {chat_id}")
            return
        name, sender_id = sender_of(msg)
        frm = msg.get("from") or {}
        is_bot = sender_id == state["bot_id"] if state["bot_id"] and frm else frm.get("is_bot", False)
        log.info(f"msg from {name}: {(msg.get('text') or msg.get('caption') or '(file)')[:80]}")
        file_meta = None
        if info := file_info(msg):
            fid, fname, ftype, fsize = info
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            dest = settings.download_dir / f"{ts}_{fname}"
            if await state["tg"].download(fid, dest):
                file_meta = dict(file_path=str(dest.resolve()), file_name=fname, file_type=ftype, file_size=fsize)
        store.store(msg, is_from_bot=is_bot, file=file_meta)

    async def poll_loop() -> None:
        # getMe here, not in lifespan: a slow or failing Telegram must not block the HTTP API
        me = await state["tg"].get_me()
        state["bot_id"] = me.get("id")
        if me:
            log.info(f"connected as @{me.get('username')} on :{settings.port}")
        else:
            log.error("getMe failed: check TELEGRAM_TOKEN, or set bridge.relay_url if api.telegram.org is blocked")
        offset = None
        while True:
            updates = await state["tg"].get_updates(offset)
            for upd in updates:
                offset = upd["update_id"] + 1
                try:
                    await handle_update(upd)
                except Exception as e:
                    log.exception(f"update {upd.get('update_id')} failed: {e}")
            if not updates:
                await asyncio.sleep(0.5)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if state["tg"] is None:
            state["tg"] = TelegramAPI(settings.token, settings.relay_url)
        task = None
        if poll:
            task = asyncio.create_task(poll_loop())
        yield
        if task:
            task.cancel()
        if isinstance(state["tg"], TelegramAPI):
            await state["tg"].close()

    app = FastAPI(title="telegram-bridge", lifespan=lifespan)
    app.state.store = store
    app.state.tagger = tagger
    app.state.handle_update = handle_update

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "port": settings.port}

    @app.post("/api/set-tag")
    async def set_tag(req: TagRequest):
        if req.name:
            tagger.by_name[req.name] = req.tag
        else:
            tagger.default = req.tag
        return {"success": True, "name": req.name, "tag": req.tag}

    @app.get("/api/tag")
    async def get_tag():
        return {"current_tag": tagger.default, "agent_tags": tagger.by_name}

    @app.post("/api/send")
    async def send(req: SendRequest):
        chat = req.chat_id or settings.chat_id
        # tags only in the personal chat; channels use their own sign-off convention
        text = tagger.apply(req.message) if chat == settings.chat_id else req.message
        if cached := dedup.get(text, chat):
            log.info(f"dedup hit: {cached.get('message_id')}")
            return cached
        result = await state["tg"].send_message(chat, text, req.reply_to_message_id)
        if not result:
            return {"success": False, "message": "Failed to send message"}
        store.store(result, is_from_bot=not req.wake)
        resp = {
            "success": True,
            "message_id": result["message_id"],
            "message": f"Message sent (message_id: {result['message_id']})",
        }
        dedup.put(text, chat, resp)
        return resp

    @app.post("/api/send_file")
    async def send_file(req: SendFileRequest):
        path = Path(req.file_path)
        if not path.is_file():
            return {"success": False, "message": f"File not found: {req.file_path}"}
        chat = req.chat_id or settings.chat_id
        result = await state["tg"].send_file(chat, path, req.caption)
        if not result:
            return {"success": False, "message": "Failed to send file"}
        ftype = "photo" if path.suffix.lower() in IMAGE_EXTS else "document"
        store.store(result, is_from_bot=True, file=dict(
            file_path=str(path), file_name=path.name, file_type=ftype, file_size=path.stat().st_size))
        return {"success": True, "message_id": result["message_id"],
                "message": f"File sent (message_id: {result['message_id']})"}

    @app.post("/api/edit")
    async def edit(req: EditRequest):
        ok = await state["tg"].edit_message(req.chat_id, req.message_id, req.text)
        return {"success": bool(ok)}

    @app.post("/api/delete")
    async def delete(req: DeleteRequest):
        ok = await state["tg"].delete_message(req.chat_id, req.message_id)
        return {"success": bool(ok)}

    @app.get("/api/messages")
    async def messages(after: str | None = None, limit: int = 20,
                       is_from_bot: int | None = None, message_id: int | None = None):
        return store.recent(limit, after, is_from_bot, message_id)

    @app.get("/api/messages/pending")
    async def pending(limit: int = 50):
        return store.pending(limit)

    @app.post("/api/messages/mark-addressed")
    async def mark(req: MarkRequest):
        return {"success": True, "updated": store.mark_addressed(req.message_ids)}

    @app.get("/api/messages/around/{message_id}")
    async def around(message_id: int, window: int = 5):
        return store.around(message_id, window)

    @app.get("/api/replies/{message_id}")
    async def replies(message_id: int):
        return store.replies(message_id)

    @app.get("/api/downloads")
    async def downloads(limit: int = 20, file_type: str | None = None):
        return store.downloads(limit, file_type)

    return app


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backup", action="store_true", help="run the backup bot (TELEGRAM_*_BACKUP)")
    args = ap.parse_args()
    settings = Settings.from_config(backup=args.backup)
    import uvicorn

    log.info(f"starting {'backup ' if args.backup else ''}bridge on {settings.host}:{settings.port}")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="warning")


if __name__ == "__main__":
    main()
