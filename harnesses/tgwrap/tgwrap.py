"""tgwrap: run a command (or watch a running PID) and ping Telegram on exit.

    tgwrap.py [--label L] [--notify-start] [--tail N] [--every S] -- <cmd...>
    tgwrap.py --pid PID [--ssh user@host] [--rc-file F] [--log F] [--label L]

Run mode: stderr streams through and its last N lines go into the ❌ ping. The
exit code is passed through (signal deaths become 128+n).

PID mode: for jobs already running without a wrapper. Polls `kill -0` (locally or
over ssh). A non-child's exit code is unknowable, so the ping says "exit code
unknown" unless --rc-file names a file the job writes its code to.

Notification target: $TGWRAP_BRIDGE_URL, else $TELEGRAM_BRIDGE_URL, else the bridge
port from config.yaml; direct Bot API ($TELEGRAM_TOKEN + $TELEGRAM_CHAT_ID) if the
bridge POST fails.
"""

from __future__ import annotations

import argparse
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, for core.*

import httpx  # noqa: E402

from core import config  # noqa: E402
from core.log import setup  # noqa: E402

log = setup("tgwrap")
HOST = socket.gethostname()


# --- formatting ------------------------------------------------------------

def fmt_duration(seconds: float) -> str:
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return " ".join(p for p in (f"{h}h" if h else "", f"{m}m" if h or m else "", f"{s}s") if p)


def exit_message(label: str, cmd: str, rc: int | None, duration: float,
                 tail: list[str], host: str = HOST) -> str:
    icon = "✅" if rc == 0 else ("❔" if rc is None else "❌")
    code = "exit code unknown" if rc is None else f"exited {rc}"
    msg = f"{icon} [{label}] {cmd[:120]} {code} ({fmt_duration(duration)})\nhost: {host}"
    if rc != 0 and tail:
        msg += "\n\nLast lines:\n" + "".join(tail).rstrip()[-1500:]
    return msg


# --- delivery --------------------------------------------------------------

def bridge_url() -> str:
    for var in ("TGWRAP_BRIDGE_URL", "TELEGRAM_BRIDGE_URL"):
        if os.environ.get(var):
            return os.environ[var].rstrip("/")
    return config.bridge_url()


def send(text: str) -> bool:
    """Best effort, never raises. Bridge first, Bot API second."""
    try:
        httpx.post(f"{bridge_url()}/api/send", json={"message": text}, timeout=10,
                   headers=config.bridge_headers()).raise_for_status()
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("bridge send failed: {}", exc)
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat:
        try:
            resp = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": text}, timeout=10)
            if not resp.is_error:
                return True
            log.warning("bot API sendMessage failed: HTTP {}", resp.status_code)
        except Exception as exc:  # noqa: BLE001 - str(exc) would include the token URL
            log.warning("bot API sendMessage failed: {}", type(exc).__name__)
    # Loud on purpose: a silently missing ping is the failure this tool exists to prevent.
    print(f"tgwrap: NOTIFICATION NOT DELIVERED: {text.splitlines()[0]}", file=sys.stderr)
    return False


# --- run mode --------------------------------------------------------------

def run_command(cmd: list[str], label: str, tail_n: int, notify_start: bool,
                every: float | None) -> int:
    cmd_str = shlex.join(cmd)
    if notify_start:
        send(f"🚀 [{label}] started\nhost: {HOST}\ncmd: {cmd_str[:200]}")
    start = time.monotonic()
    proc = subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True, bufsize=1)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda s, _f: proc.poll() is None and proc.send_signal(s))

    tail: deque[str] = deque(maxlen=tail_n)

    def pump():
        for line in iter(proc.stderr.readline, ""):
            sys.stderr.write(line)
            tail.append(line)

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    stop = threading.Event()
    if every:
        def ping():
            while not stop.wait(every):
                send(f"⏳ [{label}] still running ({fmt_duration(time.monotonic() - start)})")
        threading.Thread(target=ping, daemon=True).start()

    rc = proc.wait()
    stop.set()
    t.join(timeout=2)
    rc = 128 - rc if rc < 0 else rc
    log.info("{} exited {} after {:.0f}s", cmd_str, rc, time.monotonic() - start)
    send(exit_message(label, cmd_str, rc, time.monotonic() - start, list(tail)))
    return rc


# --- pid mode --------------------------------------------------------------

def pid_alive(pid: int, ssh: str | None = None) -> bool | None:
    """True/False, or None if we could not tell (ssh down). Never confuse the two:
    a watcher that read "ssh failed" as "still running" hung for 13 days."""
    if ssh is None:
        try:
            os.kill(pid, 0)
            # an exited but unreaped process still answers kill -0
            stat = Path(f"/proc/{pid}/stat")
            return not (stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z")
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
    r = subprocess.run(["timeout", "30", "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                        ssh, f"kill -0 {pid} 2>/dev/null && echo ALIVE || echo GONE"],
                       capture_output=True, text=True)
    out = r.stdout.strip()
    return True if out == "ALIVE" else False if out == "GONE" else None


def read_rc(path: str | None, ssh: str | None = None) -> int | None:
    if not path:
        return None
    try:
        if ssh:
            txt = subprocess.run(["timeout", "30", "ssh", ssh, f"cat {shlex.quote(path)}"],
                                 capture_output=True, text=True).stdout
        else:
            txt = Path(path).read_text()
        return int(txt.strip())
    except (OSError, ValueError):
        return None


def watch_pid(pid: int, label: str, ssh: str | None, rc_file: str | None, log_file: str | None,
              tail_n: int, poll: float, notify_start: bool) -> int:
    where = f"{ssh}:{pid}" if ssh else str(pid)
    if pid_alive(pid, ssh) is False:
        print(f"tgwrap: pid {where} is not running", file=sys.stderr)
        return 1
    if notify_start:
        send(f"👀 [{label}] watching pid {where}\nhost: {HOST}")
    start, unknown = time.monotonic(), 0
    while True:
        alive = pid_alive(pid, ssh)
        if alive is False:
            break
        unknown = unknown + 1 if alive is None else 0
        if unknown == 10:
            send(f"⚠️ [{label}] cannot reach {ssh} for 10 polls; still watching pid {pid}")
        time.sleep(poll)
    rc = read_rc(rc_file, ssh)
    tail: list[str] = []
    if log_file and not ssh and Path(log_file).exists():
        tail = Path(log_file).read_text(errors="replace").splitlines(keepends=True)[-tail_n:]
    send(exit_message(label, f"pid {where}", rc, time.monotonic() - start, tail))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tgwrap", usage=__doc__.split("\n\n")[1])
    p.add_argument("--label", default=os.environ.get("TGWRAP_LABEL", "tgwrap"))
    p.add_argument("--notify-start", action="store_true")
    p.add_argument("--tail", type=int, default=20)
    p.add_argument("--every", type=float, help="'still running' ping every S seconds")
    p.add_argument("--pid", type=int, help="watch an already-running process")
    p.add_argument("--ssh", help="user@host for --pid on a remote machine")
    p.add_argument("--rc-file", help="file the watched job writes its exit code to")
    p.add_argument("--log", help="log file whose tail goes into the ping (--pid mode)")
    p.add_argument("--poll", type=float, default=30.0)
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = p.parse_args(argv)
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if a.pid:
        return watch_pid(a.pid, a.label, a.ssh, a.rc_file, a.log, a.tail, a.poll, a.notify_start)
    if not cmd:
        p.print_usage(sys.stderr)
        return 2
    return run_command(cmd, a.label, a.tail, a.notify_start, a.every)


if __name__ == "__main__":
    raise SystemExit(main())
