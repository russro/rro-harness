from harnesses.coordination_channel import channel as C
from harnesses.coordination_channel import comms_wait as W

CH = "-42"  # fake channel id
S = C.Settings(username="your_bot", sign_as="🤖 @your_bot", personal_chat_id="111",
               channel_chat_ids=(CH,), peers=("other_bot", "third_bot"),
               max_bot_turns=3, per_peer_max_replies=2, window_s=600)


def row(i, content, chat=CH, bot=0):
    return {"id": i, "chat_id": chat, "content": content, "is_from_bot": bot}


def run(rows, guard=None, now=1000.0):
    return C.actionable(rows, S, guard or C.LoopGuard(S), now=now)


def test_signature_and_mentions():
    assert C.signer("🏠 @Other_Bot: hi") == "other_bot"
    assert C.signer("no sig @other_bot: x") is None
    assert C.mentions("ping @YOUR_BOT.", "your_bot")
    assert not C.mentions("ping @your_bot_backup", "your_bot")
    assert C.sign("status?", S, to="other_bot") == "🤖 @your_bot: @other_bot status?"


def test_personal_vs_channel_and_quick_ack():
    out = run([row(1, "hi", chat="111"), row(2, "🏠 @other_bot: @your_bot check X"),
               row(3, "🏠 @other_bot: @third_bot check Y"), row(4, "random", chat="999")])
    assert [m["id"] for m in out] == [1, 2]
    assert out[0]["_quick_ack"] is True
    assert out[1]["_quick_ack"] is False and out[1]["_from_peer"] == "other_bot"
    assert out[1]["_reply_chat_id"] == CH


def test_own_signature_does_not_wake_us():
    # our handle is in our own signature; that alone must not count as a mention
    assert run([row(1, "🤖 @your_bot: @other_bot done, results in my-project/results")]) == []
    # a peer signature followed by no mention of us
    assert run([row(2, "🏠 @other_bot: thanks")]) == []
    # bridge-stored own sends
    assert run([row(3, "@your_bot note to self", bot=1)]) == []


def test_bot_streak_stops_ping_pong():
    g = C.LoopGuard(S)
    rows = [row(1, "🏠 @other_bot: @your_bot q1"), row(2, "🤖 @your_bot: @other_bot a1"),
            row(3, "🏠 @other_bot: @your_bot q2")]
    out = run(rows, g)
    assert [m["id"] for m in out] == [1]  # streak hits 3 at row 3
    # a human post resets the streak
    out = run([row(4, "@your_bot please continue"), row(5, "🏠 @other_bot: @your_bot q3")], g)
    assert [m["id"] for m in out] == [4, 5]


def test_per_peer_budget_window():
    g = C.LoopGuard(S)
    got = []
    for i in range(4):
        rows = [row(10 + 2 * i, "human says hi"), row(11 + 2 * i, f"🏠 @other_bot: @your_bot q{i}")]
        got += [m["id"] for m in run(rows, g, now=1000.0 + i)]
    assert got == [11, 13]  # budget of 2 per window
    assert [m["id"] for m in run([row(50, "🏠 @other_bot: @your_bot later")], g, now=1000.0 + 700)] == [50]


def test_from_config_reads_section(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHANNEL_CHAT_ID", CH)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
    cfg = {"bot": {"username": "your_bot"},
           "coordination": {"sign_as": "🤖 @your_bot", "peers": [{"handle": "@other_bot"}], "max_bot_turns": 4}}
    s = C.Settings.from_config(cfg)
    assert s.peers == ("other_bot",) and s.max_bot_turns == 4 and CH in s.channel_chat_ids


def test_comms_wait_cursor_catches_early_reply():
    rows = [row(5, "old"), row(6, "🤖 @your_bot: @other_bot go")]
    cur = W.cursor(rows)
    # the reply lands before wait() starts polling
    rows.append(row(7, "🏠 @other_bot: @your_bot done"))
    hits = W.wait(cur, timeout=0, interval=0, fetch_fn=lambda n: rows, sleep=lambda s: None,
                  chat_id=CH, from_peer="other_bot")
    assert [m["id"] for m in hits] == [7]


def test_comms_wait_times_out_and_filters():
    rows = [row(1, "🏠 @third_bot: @your_bot wrong peer"), row(2, "[co-lead | claude:opus] x")]
    t = iter(range(100))
    hits = W.wait(0, timeout=3, interval=1, fetch_fn=lambda n: rows, sleep=lambda s: None,
                  clock=lambda: next(t), from_peer="other_bot")
    assert hits == []
    assert W.match(rows[1], 0, prefix="[co-lead")
