"""R1: the bot token and bridge bearer never reach a log sink."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from core import log as rlog
from core.bridge import TelegramAPI
from harnesses.tgwrap import tgwrap

BOT_TOKEN = "123456:SECRET-BOT-TOKEN_abc"
BEARER = "bridge-bearer-value-xyz"


@pytest.fixture
def captured():
    """A sink formatted like the real ones (patcher + redacted traceback)."""
    lines: list[str] = []
    sink = rlog.logger.add(lines.append, format=rlog._formatter("{message}"))
    yield lines
    rlog.logger.remove(sink)


def test_redact_patterns(monkeypatch):
    monkeypatch.setenv("BRIDGE_TOKEN", BEARER)
    out = rlog.redact(f"url http://x/file/bot{BOT_TOKEN}/a.pdf Authorization: Bearer abc.def "
                      f"raw {BEARER}")
    assert "SECRET" not in out and "abc.def" not in out and BEARER not in out
    assert "bot<redacted>" in out


def test_logged_message_and_traceback_are_redacted(captured, monkeypatch):
    monkeypatch.setenv("BRIDGE_TOKEN", BEARER)
    log = rlog.setup("bridge")
    log.warning(f"leak bot{BOT_TOKEN} {BEARER}")
    try:
        raise RuntimeError(f"for url 'http://relay.invalid/bot{BOT_TOKEN}/getMe'")
    except RuntimeError:
        log.exception("boom")
    text = "".join(captured)
    assert "SECRET-BOT-TOKEN" not in text and BEARER not in text
    assert "RuntimeError: for url" in text  # traceback still logged, just redacted


def test_download_404_does_not_log_token(captured, tmp_path):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "documents/x.pdf"}})
        return httpx.Response(404, text="not found")

    async def run(tmp):
        api = TelegramAPI(BOT_TOKEN, relay_url="http://relay.invalid")
        api.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await api.download("fid", tmp)
        finally:
            await api.close()

    assert asyncio.run(run(tmp_path / "x.pdf")) is False
    text = "".join(captured)
    assert "download failed: HTTP 404" in text
    assert "SECRET-BOT-TOKEN" not in text


def test_call_transport_error_does_not_log_token(captured):
    def handler(req):
        raise httpx.ConnectError(f"cannot reach {req.url}")

    async def run():
        api = TelegramAPI(BOT_TOKEN, relay_url="http://relay.invalid")
        api.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await api.get_me()
        finally:
            await api.close()

    assert asyncio.run(run()) == {}
    assert "SECRET-BOT-TOKEN" not in "".join(captured)


def test_tgwrap_bot_api_fallback_does_not_log_token(monkeypatch, captured):
    monkeypatch.setenv("TELEGRAM_TOKEN", BOT_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setenv("TGWRAP_BRIDGE_URL", "http://bridge.invalid")

    def fake_post(url, **kw):
        req = httpx.Request("POST", url)
        if "bridge.invalid" in url:
            raise httpx.ConnectError("bridge down", request=req)
        return httpx.Response(401, request=req)

    monkeypatch.setattr(tgwrap.httpx, "post", fake_post)
    assert tgwrap.send("hi") is False
    text = "".join(captured)
    assert "HTTP 401" in text
    assert "SECRET-BOT-TOKEN" not in text
