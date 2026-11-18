"""Read the state of an interactive agent pane from `tmux capture-pane -e -p` output.

    python pane_state.py classify  < capture     → idle | busy | unsent | blocked | unknown
    python pane_state.py verify MSG_FILE < capture → delivered | in_box | pasted | not_seen
    python pane_state.py shell-config             → timing vars for tmux_send.sh

classify: idle/busy = safe to type (busy queues the message between tool calls).
unsent = the input box holds real, non-dim text, possibly the user's: never overwrite it.
blocked = permission prompt / menu / dialog: typing would answer it.
Dim text (SGR 2) in the box is an autosuggestion and counts as empty.

Patterns are for Claude Code's TUI and come from config (`tmux_send`), so other CLIs
only need a config change.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root

from core import config  # noqa: E402

SGR = re.compile(r"\x1b\[([0-9;]*)m")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
RULE_CHARS = "─━-"

DEFAULTS = {
    "prompt_markers": ["❯", ">"],
    "blocked_patterns": [r"Do you want to", r"\b1\. Yes\b", r"Enter to confirm", r"trust (the files|this folder)",
                         r"Compacting conversation", r"Select an option"],
    "placeholder_patterns": [r'^Try "', r"Press up to edit queued messages"],
    "busy_patterns": [r"esc to interrupt"],
    "settle_s": 1.5,
    "verify_wait_s": 5,
    "max_enter_retries": 3,
}


def settings(cfg: dict | None = None) -> dict:
    return {**DEFAULTS, **(config.get("tmux_send", {}, cfg) or {})}


def plain(line: str) -> str:
    return ANSI.sub("", line).replace("\xa0", " ")


def _is_rule(line: str) -> bool:
    p = plain(line).strip()
    return len(p) >= 10 and sum(c in RULE_CHARS for c in p) / len(p) > 0.9


def non_dim_text(line: str) -> str:
    """Visible characters that are not rendered dim (SGR 2)."""
    out, dim, pos = [], False, 0
    line = re.sub(r"\x1b\[[0-9;?]*[A-Za-ln-z]", "", line)  # drop non-SGR escapes
    for m in SGR.finditer(line):
        if not dim:
            out.append(line[pos:m.start()])
        codes = [c for c in m.group(1).split(";") if c] or ["0"]
        for c in codes:
            if c == "2":
                dim = True
            elif c in ("0", "22"):
                dim = False
        pos = m.end()
    if not dim:
        out.append(line[pos:])
    return "".join(out).replace("\xa0", " ")


def _lines(capture: str) -> list[str]:
    return [ln for ln in capture.splitlines() if plain(ln).strip()]


def find_box(lines: list[str]) -> tuple[int, int] | None:
    """Indices (top_rule, bottom_rule) of the last input box."""
    rules = [i for i, ln in enumerate(lines) if _is_rule(ln)]
    for a, b in zip(reversed(rules[:-1]), reversed(rules[1:])):
        if b - a >= 2:
            return a, b
    return None


def box_text(lines: list[str], box: tuple[int, int], markers: list[str]) -> tuple[str, str] | None:
    """(non-dim text, plain text) inside the box, prompt marker removed. None if no prompt line."""
    inner = lines[box[0] + 1:box[1]]
    first = plain(inner[0]).lstrip()
    marker = next((m for m in markers if first.startswith(m)), None)
    if marker is None:
        return None
    nd = " ".join(non_dim_text(ln) for ln in inner)
    pl = " ".join(plain(ln) for ln in inner)
    nd = nd.replace(marker, "", 1).strip()
    pl = pl.strip()[len(marker):].strip()
    return nd, pl


def classify(capture: str, cfg: dict | None = None) -> str:
    s = settings(cfg)
    lines = _lines(capture)
    tail = "\n".join(plain(ln) for ln in lines[-15:])
    if any(re.search(p, tail) for p in s["blocked_patterns"]):
        return "blocked"
    box = find_box(lines)
    if box is None:
        return "unknown"
    bt = box_text(lines, box, s["prompt_markers"])
    if bt is None:
        return "unknown"  # rules without a prompt line: a log banner, a menu, or another TUI
    nd, pl = bt
    if nd and not any(re.search(p, pl) for p in s["placeholder_patterns"]):
        return "unsent"
    if any(re.search(p, tail, re.I) for p in s["busy_patterns"]):
        return "busy"
    return "idle"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def verify(capture: str, message: str, cfg: dict | None = None) -> str:
    """After a send: did the message leave the box and land in the transcript?"""
    s = settings(cfg)
    lines = _lines(capture)
    box = find_box(lines)
    if box is not None:
        bt = box_text(lines, box, s["prompt_markers"])
        if bt and "[Pasted text" in bt[1]:
            return "pasted"
        if bt and bt[0] and not any(re.search(p, bt[1]) for p in s["placeholder_patterns"]):
            return "in_box"
        above = lines[:box[0]]
    else:
        above = lines
    head = " ".join(_norm(message).split()[:5])
    transcript = _norm(" ".join(plain(ln) for ln in above))
    return "delivered" if head and head in transcript else "not_seen"


def main(argv: list[str]) -> int:
    if argv[:1] == ["classify"]:
        print(classify(sys.stdin.read()))
        return 0
    if argv[:1] == ["verify"] and len(argv) == 2:
        r = verify(sys.stdin.read(), Path(argv[1]).read_text())
        print(r)
        return 0 if r == "delivered" else 1
    if argv[:1] == ["shell-config"]:
        s = settings()
        print(f"SETTLE={s['settle_s']} VERIFY_WAIT={s['verify_wait_s']} RETRIES={int(s['max_enter_retries'])}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
