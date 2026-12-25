"""Run the engine as config.yaml says.

    python -m engine            run it
    python -m engine --check    look whether everything it needs is there; starts nothing
    python -m engine --status   what it is doing. Exit code 1 if it gave no sign of life for 2 minutes: for a check from outside
    python -m engine --routines what comes back when, whose it is, and how it went the last time. Exit code 1 if one is late
    python -m engine --release  don't wait for the end of a usage limit or a missing login: try again now
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import sqlite3
import sys
import time
from pathlib import Path

from core import config

NEEDS = {"slack": ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"), "discord": ("DISCORD_TOKEN",)}


def setting(key: str, default=None):
    value = config.get(f"engine.{key}")
    return default if value is None else value


def problems() -> list[str]:
    out, app, agent = [], setting("chat", "slack"), setting("agent", "claude")
    if app not in NEEDS:
        out.append(f"engine.chat is {app!r}; it can be {' or '.join(NEEDS)}")
    out += [f"{name} is missing in .env" for name in NEEDS.get(app, ()) if not os.environ.get(name)]
    if not any((setting("channels") or {}).values()):
        out.append("engine.channels names nobody, so nobody could write to it")
    program = agent if agent in ("claude", "codex") else ((config.get(f"backends.{agent}") or {}).get("first") or "").split(" ")[0]
    if not program:
        out.append(f"engine.agent is {agent!r}, and `backends` has no such entry")
    elif not shutil.which(program):
        out.append(f"the command {program} is not in PATH")
    if (path := setting("instructions")) and not config.resolve_path(path).is_file():
        out.append(f"there is no file {path} (engine.instructions)")
    if path := setting("routines"):
        from engine.routines import Wrong, read
        try:
            read(config.resolve_path(path).read_text(), people())
        except (OSError, Wrong) as e:
            out.append(f"{path} (engine.routines): {e}")
    return out


def people() -> dict[str, set[str]]:
    return {str(c): {str(u) for u in users or []} for c, users in (setting("channels") or {}).items()}


def folder(lane: str) -> Path:
    """The lane's own folder. Agents with one account can still open each other's: only separate accounts or containers prevent that."""
    path = config.resolve_path(setting("workspace", "~/engine-workspace")) / re.sub(r"[^A-Za-z0-9_.-]", "_", lane)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def make_agent(lane: str):
    from agents.base import CommandAgent
    from agents.process import clean_env
    from agents.stream import ClaudeAgent, CodexAgent
    kind, env = setting("agent", "claude"), clean_env(setting("env", []))
    if known := {"claude": ClaudeAgent, "codex": CodexAgent}.get(kind):
        return known(str(folder(lane)), setting("model", ""), setting("args", []), setting("permissions"), env, setting("timeout_s", 3600))
    return CommandAgent(kind, config.get(f"backends.{kind}"), setting("model", ""), str(folder(lane)), env, setting("timeout_s", 3600))


def make_chat():
    downloads = config.resolve_path(setting("db", "state/engine.db")).parent / "downloads"
    if setting("chat", "slack") == "discord":
        from chat.discord_app import DiscordChat
        return DiscordChat(os.environ["DISCORD_TOKEN"], people(), downloads)
    from chat.slack_app import SlackChat
    return SlackChat(os.environ["SLACK_BOT_TOKEN"], os.environ["SLACK_APP_TOKEN"], people(), downloads)


def make_router():
    if setting("router", "observe") not in ("observe", "on", True):
        return None
    from harnesses.model_router import router
    names = {"small": "sonnet", "large": "opus", **setting("router_models", {})}

    def suggest(texts, lane):
        found = router.look([{"content": t} for t in texts])
        model = router.choose(found, "large", None)[0]
        return names["small"] if model == router.TINY else names["large"] if model == "large" else model
    return suggest


def make_routines(store):
    if not (path := setting("routines")):
        return None
    from agents.process import clean_env
    from engine.routines import Routines
    return Routines(store, config.resolve_path(path), people(), clean_env(setting("env", [])))


def make_hear():
    if not setting("voice", False):
        return None
    from harnesses.transcriber.transcriber import text_of
    return text_of


def make_engine():
    from engine.engine import Engine, Settings
    from engine.store import Store
    file = setting("instructions")
    secrets = [v for k, v in os.environ.items() if re.search(r"TOKEN|SECRET|PASSWORD|API_KEY", k) and len(v) >= 8]
    asked = dict(setting("settings", {}))
    asked.setdefault("instructions", (lambda lane: config.resolve_path(file).read_text()) if file else "")
    asked.setdefault("send_from", (lambda lane: [folder(lane)]) if setting("send_files", False) else [])
    store = Store(config.resolve_path(setting("db", "state/engine.db")))
    return Engine(make_chat(), make_agent, store, Settings(secrets=secrets, **asked), hear=make_hear(),
                  router=make_router(), route=setting("router") in ("on", True), routines=make_routines(store))


async def run() -> None:
    task = asyncio.current_task()
    for s in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(s, task.cancel)  # in good order: agents end, their messages go back into the queue
    try:
        await make_engine().run()
    except asyncio.CancelledError:
        pass


def status(path: Path) -> tuple[str, bool]:
    if not path.is_file():
        return f"{path} is not there: it has never run", False
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    beat = float((db.execute("SELECT value FROM meta WHERE key='beat'").fetchone() or [0])[0])
    now = time.time()
    lines = [f"last sign of life: {now - beat:.0f} s ago" if beat else "no sign of life yet"]
    lines += [f"running: {lane} for {now - t:.0f} s" for lane, t in db.execute("SELECT lane, started FROM runs WHERE state IN ('running','handover')")]
    lines += [f"waiting: {n} in {lane}" for lane, n in db.execute("SELECT lane, count(*) FROM inbox WHERE state='queued' GROUP BY lane")]
    lines += [f"not sent yet: {n} in {lane}" for lane, n in db.execute("SELECT lane, count(*) FROM outbox WHERE state='queued' GROUP BY lane")]
    lines += [f"on hold: {p} until {time.ctime(until)} ({why})" for p, until, why in db.execute("SELECT provider, until, why FROM holds WHERE until>?", (now,))]
    return "\n".join(lines), now - beat < 120


def routines(path: Path) -> tuple[str, bool]:
    from engine.routines import health, line
    from engine.store import Store
    if not setting("routines"):
        return "engine.routines names no file", True
    if not path.is_file():
        return f"{path} is not there: it has never run", False
    r = make_routines(Store(path))
    found = [health(r.store, x) for x in r.plan.routines.values()]
    return "\n".join([line(h) for h in found] + ([f"can't be read: {r.trouble}"] if r.trouble else [])) or "no routines", not r.trouble and not any(h.late for h in found)


def main(argv: list[str]) -> int:
    os.umask(0o077)
    config.load_dotenv()
    db = config.resolve_path(setting("db", "state/engine.db"))
    if "--status" in argv:
        text, alive = status(db)
        print(text)
        return 0 if alive else 1
    if "--routines" in argv:
        text, well = routines(db)
        print(text)
        return 0 if well else 1
    if "--release" in argv:
        from engine.store import Store
        print(f"{Store(db).do('UPDATE holds SET until=0')} released; the engine sees it within a minute")
        return 0
    if wrong := problems():
        print("\n".join(f"- {w}" for w in wrong), file=sys.stderr)
        return 2
    if "--check" in argv:
        print(json.dumps({k: setting(k) for k in ("chat", "agent", "model", "workspace", "permissions", "send_files", "router", "voice", "routines")}, indent=1))
        return 0
    from core.log import setup
    setup("engine")
    asyncio.run(run())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
