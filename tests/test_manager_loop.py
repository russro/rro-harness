import json
import sys

from core import config
from core.manager_loop import (Chats, Cycle, ManagerLoop, attach_reply_context, build_prompt,
                               classify_error, cycle_nudge, drop_noise, filter_actionable,
                               pointer_prompt, render_command, stop_requested)

CHATS = Chats(personal=111, channels={-5: "coord"}, bot_username="your_bot", sign_as="🤖 @your_bot")


def msg(i, chat=111, text="hi", **kw):
    return {"id": i, "message_id": 100 + i, "chat_id": chat, "content": text, **kw}


def test_filter_actionable():
    msgs = [msg(1), msg(2, -5, "chatter"), msg(3, -5, "@your_bot status?"),
            msg(4, -5, "🤖 @your_bot: my own post"), msg(5, 999, "@your_bot"), msg(6, text="[System] x")]
    out = filter_actionable(msgs, CHATS)
    assert [m["id"] for m in out] == [1, 3]
    assert out[1]["_source"] == "channel:coord" and out[1]["_reply_chat_id"] == "-5"


def test_stop_detection():
    assert stop_requested([msg(1, text=" /stop "), msg(2, text="stop the job later")]) == [1]


def test_reply_context_attached():
    msgs = attach_reply_context([msg(1, reply_to_message_id=50), msg(2)],
                                lambda mid: {"sender_name": "Bot", "content": f"orig {mid}"})
    assert msgs[0]["_reply_to"]["content"] == "orig 50" and "_reply_to" not in msgs[1]


def test_drop_noise():
    rows = [{"is_from_bot": 1, "content": "⏳ Working on it"},
            {"is_from_bot": 1, "content": "✅ [train] my-job exited 0 (12m)"},
            {"is_from_bot": 1, "content": "real answer"}, {"is_from_bot": 0, "content": "⏳ Working"}]
    assert [r["content"] for r in drop_noise(rows)] == ["real answer", "⏳ Working"]


def test_cycle_window():
    c = Cycle(3)
    seen = []
    for _ in range(4):
        seen.append((c.mode, c.ending))
        c.advance(ok=True)
    assert seen == [("first", False), ("continue", False), ("continue", True), ("first", False)]
    c.advance(ok=True)
    c.advance(ok=False)  # error resets the window
    assert c.mode == "first"


def test_cycle_nudge(tmp_path):
    c = Cycle(2)
    assert cycle_nudge(c, tmp_path / "h.md") == ""
    c.advance(True)
    assert "CYCLE ENDING" in cycle_nudge(c, tmp_path / "h.md")
    assert "STATELESS" in cycle_nudge(Cycle(1), tmp_path / "h.md")


def test_build_prompt_first_vs_continue():
    first = build_prompt("first", [msg(1)], system="SYS", context="CTX", nudges=["be brief"])
    cont = build_prompt("continue", [msg(1)], system="SYS", context="CTX", nudges=["be brief"])
    assert first.startswith("SYS") and "CTX" in first
    assert "SYS" not in cont and "CTX" not in cont
    assert cont.index("NEW TELEGRAM MESSAGES") < cont.index("- be brief")


def test_pointer_prompt(tmp_path):
    assert pointer_prompt("short", 100, tmp_path) == "short"
    p = pointer_prompt("x" * 200, 100, tmp_path)
    path = p.split(" at ")[1].split(" and ")[0]
    assert open(path).read() == "x" * 200


def test_render_command_keeps_prompt_one_arg():
    argv = render_command("claude --print --model {model} -p {prompt}", prompt="a 'b' $HOME; rm -rf /",
                          model="opus", workspace="/w")
    assert argv == ["claude", "--print", "--model", "opus", "-p", "a 'b' $HOME; rm -rf /"]


def test_example_backends_render():
    for name, b in config.load(config.REPO_ROOT / "config.example.yaml")["backends"].items():
        for mode in ("first", "continue"):
            argv = render_command(b[mode], prompt="P", model="m", workspace="/w")
            assert "P" in argv, (name, mode)


def test_classify_error():
    b = {"rate_limit_patterns": ["hit your limit"], "auth_patterns": ["/login"]}
    assert classify_error("... You've hit your limit ...", b) == "rate_limit"
    assert classify_error("please run /login", b) == "auth"
    assert classify_error("Traceback", b) is None


class FakeBridge:
    def __init__(self, pending):
        self._pending = pending
        self.marked, self.sent, self.tags = [], [], []

    def pending(self, limit=50):
        out, self._pending = self._pending, []
        return out

    def mark(self, ids):
        self.marked += ids

    def recent(self, limit=40):
        return []

    def message(self, mid):
        return None

    def set_tag(self, tag):
        self.tags.append(tag)

    def notify(self, text, chat_id=None):
        self.sent.append(text)


def test_tick_end_to_end(tmp_path, monkeypatch):
    """Full tick with a fake CLI: python echoes its argv into the stream log."""
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
    cfg = config.load(config.REPO_ROOT / "config.example.yaml")
    cfg = json.loads(json.dumps(cfg))
    cfg.update(workspace=str(tmp_path), state_dir=str(tmp_path / "state"), log_dir=str(tmp_path / "logs"))
    fake = f"{sys.executable} -c \"import sys; print('ARGS', sys.argv[1:])\" {{prompt}}"
    cfg["backends"]["fake"] = {"first": fake, "continue": fake + " --continue"}
    cfg["manager"].update(backend="fake", model="m", cycle_messages=2, pointer_threshold=10_000_000)
    bridge = FakeBridge([msg(1, text="hello"), msg(2, -77, text="unknown chat")])
    loop = ManagerLoop(cfg, bridge=bridge)
    assert loop.tick() is True
    assert bridge.marked == [1, 2] and bridge.tags == ["fake:m"]
    out = loop.stream_log.read_text()
    assert "hello" in out and "NEW TELEGRAM MESSAGES" in out
    assert loop.cycle.mode == "continue"
    bridge._pending = [msg(3, text="again")]
    loop.tick()
    assert "--continue" in loop.stream_log.read_text() and "CYCLE ENDING" in loop.stream_log.read_text()
    assert loop.cycle.mode == "first"


def test_channel_filter_uses_loop_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
    monkeypatch.setenv("TELEGRAM_CHANNEL_CHAT_ID", "-5")
    cfg = json.loads(json.dumps(config.load(config.REPO_ROOT / "config.example.yaml")))
    cfg.update(workspace=str(tmp_path), state_dir=str(tmp_path / "s"), log_dir=str(tmp_path / "l"))
    cfg["coordination"].update(max_bot_turns=3, peers=[{"handle": "other_bot"}])
    loop = ManagerLoop(cfg, bridge=FakeBridge([]))
    peer = [msg(i, -5, "🏠 @other_bot: @your_bot ping") for i in range(4)]
    out = loop.channel_filter(peer)
    assert len(out) == 2  # streak includes the current post: 3rd bot post in a row is dropped
