"""Which model answers (harnesses/model_router)."""
import json

import pytest

import harnesses.model_router.router as r


def pick(text, before=None, tight="", **more):
    return r.choose(r.look([{"content": text, **more}]), "opus", before, tight)[:2]


@pytest.mark.parametrize("text, want", [
    ("good morning!", ("sonnet", "")), ("what time is the game?", ("sonnet", "")),
    ("can you analyze this data", ("opus", "")), ("x" * 1300, ("opus", "")), ("```print(1)```", ("opus", "")),
    ("tell me about " + "cats and dogs " * 25, ("opus", "low")),  # neither small nor clearly work
    ("that's wrong", ("opus", "")), ("use opus: good morning", ("opus", "")), ("use Sonnet to analyze this", ("sonnet", "")),
])
def test_new_session(text, want):
    assert pick(text) == want


def test_a_file_is_work():
    assert pick("here", file_path="/tmp/a.pdf") == ("opus", "")


def test_a_session_only_goes_up():
    son, op = {"model": "sonnet"}, {"model": "opus", "effort": "low"}
    assert pick("thanks", son) == ("sonnet", "") and pick("thanks", op) == ("opus", "low")
    assert pick("still broken", son)[0] == "opus" and pick("ok", {**son, "up": "the last run took many steps"})[0] == "opus"
    assert pick("analyze this", {**son, "asked": "sonnet"})[0] == "sonnet"  # the person's word holds
    assert pick("use sonnet", op)[0] == "sonnet"


def test_a_scheduled_job_is_small_only_while_the_plan_is_tight():
    job = "⏰ " + "look at the news and send a summary " * 10
    assert pick(job) == ("opus", "low") and pick(job, tight="60%") == ("sonnet", "")


def test_what_is_written_down(tmp_path, monkeypatch):
    monkeypatch.setattr(r, "DIR", tmp_path / "router")
    stream = tmp_path / "s"
    use = {"type": "assistant", "session_id": "S", "message": {"content": [{"type": "tool_use"}]}}
    stream.write_text("\n".join(json.dumps({**use, "message": {**use["message"], "id": i}}) for i in range(30))
                      + "\n" + json.dumps({"type": "result", "session_id": "S", "total_cost_usd": 0.5, "duration_ms": 9000}))
    assert r.pick([{"content": "a secret hello", "message_id": 7, "chat_id": 1}], "opus", "").startswith("sonnet - ")
    r.ran(str(stream), "ok")
    log = (tmp_path / "router/log.jsonl").read_text()
    assert "secret" not in log and json.loads(log)["steps"] == 30 and json.loads(log)["ids"] == [7]
    assert r.pick([{"content": "ok"}], "opus", "S").startswith("opus - up from sonnet, the last run took many steps")
    r.ran(str(stream), "ok")
    assert r.pick([{"content": "ok"}], "opus", "older").startswith("opus")  # a session from before the router
