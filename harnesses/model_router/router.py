"""Which model answers: a small one for small things, the large one for work and whenever it is not clear. Simple rules, no AI, nothing leaves the machine.

It chooses when a session starts, because each model has a cache of its own and switching costs a full reading. During a session it only
goes up: when a bigger job comes, when the person says something was wrong, or after a run on the small model that failed or took long.
"use opus" or "use sonnet" in a message always wins, for that session.

Every choice and how it went is a line in data/router/log.jsonl of the agent's folder (message IDs and numbers, no text; the text is in
the message store). That is what a calibrated router can be trained on and measured against.

Your loop calls it before and after each run (README.md):
    pick <large model> <session that goes on, or "">   messages on stdin; prints "<model> <effort or -> <why>"
    ran <stream> <result>                              after the run: how it went
Standard library only: runs on system python3.
"""
import json
import os
import re
import sys
import time
from pathlib import Path

DIR = Path(os.environ.get("ROUTER_DIR", "data/router"))
SMALL, LONG = 280, 1200  # characters of all new messages together
MANY_STEPS = 25          # a run on the small model that took more was no small thing
TINY = os.environ.get("ROUTER_SMALL", "sonnet")

ASKED = re.compile(r"\b(?:use|with|switch to|take)\s+(opus|sonnet)\b", re.I)
WORK = re.compile(r"\b(analy[sz]\w*|statistic\w*|regression|model(?:s|ing|ling)?|simulat\w*|blender|render\w*|figure|plot|code|coding|script\w*|debug\w*|"
                  r"bug|errors?|implement\w*|build|refactor\w*|pipeline|deploy|databases?|research\w*|literature|papers?|manuscript|proposal|grant|"
                  r"essay|draft\w*|rewrite|review\w*|compare|strateg\w*|plan(?:s|ning)?|design\w*|prove|proof|derive|calculat\w*|contract|"
                  r"legal|medical|diagnos\w*|dos(?:e|age)|tax(?:es)?|invest\w*|thorough\w*|in depth|deep dive|step by step)\b", re.I)
WRONG = re.compile(r"\b(that'?s (?:wrong|not (?:right|correct|what))|not what i (?:asked|meant|wanted)|incorrect|you (?:missed|forgot|misunderstood)|"
                   r"still (?:wrong|broken|not working|doesn'?t work)|didn'?t work|doesn'?t work|try again|are you sure)\b", re.I)


def load() -> dict:
    try:
        return json.loads((DIR / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def save(s: dict) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    (DIR / ".gitignore").write_text("*\n")
    (DIR / "state.new").write_text(json.dumps(s))
    (DIR / "state.new").replace(DIR / "state.json")


def text(m: dict) -> str:
    return (m.get("content") or "").strip()


def look(msgs: list) -> dict:
    """What the rules go by, and what is written down about the messages."""
    said = "\n".join(text(m) for m in msgs)
    asked = ASKED.findall(said)
    return {"chars": len(said), "messages": len(msgs), "files": sum(bool(m.get("file_path")) for m in msgs),
            "work": sorted({w.lower() for w in WORK.findall(said)}), "wrong": bool(WRONG.search(said)),
            "code": "```" in said, "asked": asked[-1].lower() if asked else "", "woken": bool(msgs) and all(text(m).startswith("⏰") for m in msgs)}


def big(f: dict) -> str:
    return ("a long message" if f["chars"] >= LONG else "a file" if f["files"] else "code" if f["code"]
            else f"work: {', '.join(f['work'][:3])}" if f["work"] else "")


def choose(f: dict, base: str, before: dict | None, tight: str = "") -> tuple:
    """(model, effort, why). before: the last choice, if its session goes on."""
    if f["asked"]:
        return f["asked"], "", f"asked for {f['asked']}"
    if before:
        if before["model"] != TINY or before.get("asked"):
            return before["model"], before.get("effort", ""), "the session goes on"
        up = big(f) or ("something was wrong" if f["wrong"] else "") or before.get("up", "")
        return (base, "", f"up from {TINY}, {up}") if up else (TINY, "", "the session goes on")
    if why := big(f):
        return base, "", why
    if f["wrong"]:
        return base, "", "something was wrong"
    if f["woken"] and tight:
        return TINY, "", "a scheduled job while the plan is tight"
    if f["chars"] <= SMALL:
        return TINY, "", "a short message"
    return base, "low", "not clear"


def pick(msgs: list, base: str, session: str, tight: str = "") -> str:
    s, f = load(), look(msgs)
    before = s.get("last") if session and s.get("session") == session else None
    if session and not before:  # started before there was a router: leave it as it is
        before = {"model": base}
    model, effort, why = choose(f, base, before, tight)
    s["now"] = {"at": time.time(), "ids": [m.get("message_id") for m in msgs], "chat": str(msgs[-1].get("chat_id")) if msgs else "",
                "new_session": not session, **f, "model": model, "effort": effort, "why": why, **({"used": used} if (used := os.environ.get("ROUTER_USED", "").strip()) else {})}
    s["now"]["asked"] = f["asked"] or (before or {}).get("asked", "")
    save(s)
    return f"{model} {effort or '-'} {why}"


def outcome(stream: str) -> dict:
    out = {"session": "", "steps": 0, "tools": 0, "cost": None, "seconds": None}
    seen = set()
    for line in open(stream, errors="replace"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        out["session"] = e.get("session_id") or out["session"]
        if e.get("type") == "assistant" and not e.get("parent_tool_use_id"):
            m = e.get("message") or {}
            seen.add(m.get("id"))
            out["tools"] += sum(isinstance(c, dict) and c.get("type") == "tool_use" for c in m.get("content") or [])
        elif e.get("type") == "result":
            out.update(cost=e.get("total_cost_usd"), seconds=round((e.get("duration_ms") or 0) / 1000))
    out["steps"] = len(seen)
    return out


def ran(stream: str, result: str) -> str:
    s = load()
    now = s.pop("now", None)
    if not now:
        return ""
    o = outcome(stream)
    DIR.mkdir(parents=True, exist_ok=True)
    with (DIR / "log.jsonl").open("a") as log:
        log.write(json.dumps({**now, "result": result, **o}, ensure_ascii=False) + "\n")
    up = "" if now["model"] != TINY else "the last run failed" if result == "failed" else "the last run hit a time limit" if result == "timeout" \
        else "the last run took many steps" if o["steps"] > MANY_STEPS else ""
    if o["session"] and result != "failed":
        s.update(session=o["session"], last={"model": now["model"], "effort": now["effort"], "asked": now["asked"], "up": up})
    save(s)
    return f"router: {now['model']}, {result}, {o['steps']} steps"


if __name__ == "__main__":
    if sys.argv[1] == "pick":
        try:
            given = json.load(sys.stdin)
        except ValueError:
            given = []
        print(pick(given, sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "", os.environ.get("PLAN_TIGHT", "")))
    else:
        print(ran(*sys.argv[2:4]))
