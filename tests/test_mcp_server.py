import asyncio
import json

import httpx

from core.mcp_server import BridgeClient, build_server


def make_server():
    calls = []

    def handler(request: httpx.Request):
        body = json.loads(request.content) if request.content else None
        assert request.headers["authorization"] == "Bearer tok"
        calls.append((request.method, request.url.path, dict(request.url.params), body))
        return httpx.Response(200, json={"success": True, "message_id": 1} if request.method == "POST" else [])

    bridge = BridgeClient("http://bridge.test", transport=httpx.MockTransport(handler),
                          headers={"Authorization": "Bearer tok"})
    return build_server(bridge), calls


def call(server, name, **args):
    return asyncio.run(server.call_tool(name, args))


def test_tools_registered():
    server, _ = make_server()
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"send_message", "notify_user", "send_file", "get_replies_to_message",
            "get_message_context", "list_messages", "list_downloads"} <= names


def test_send_message_drops_none_fields():
    server, calls = make_server()
    call(server, "send_message", message="hi")
    assert calls[-1] == ("POST", "/api/send", {}, {"message": "hi"})


def test_get_message_context_hits_around():
    server, calls = make_server()
    call(server, "get_message_context", message_id=77, window=3)
    assert calls[-1][:3] == ("GET", "/api/messages/around/77", {"window": "3"})


def test_context_passes_chat_id():
    server, calls = make_server()
    call(server, "get_message_context", message_id=77, window=3, chat_id=-5)
    assert calls[-1][2] == {"window": "3", "chat_id": "-5"}


def test_client_reads_token_and_port_from_config(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("BRIDGE_TOKEN=from-dotenv\n")
    monkeypatch.setenv("RROH_ENV_FILE", str(env))
    monkeypatch.setenv("BRIDGE_TOKEN", "from-shell")  # .env wins (audit #15)
    monkeypatch.delenv("TELEGRAM_BRIDGE_URL", raising=False)
    c = BridgeClient()
    assert c.headers == {"Authorization": "Bearer from-dotenv"}
    assert c.url == "http://127.0.0.1:8443"
