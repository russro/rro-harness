"""tmux_send: pane classification on synthetic captures, plus a send/verify run against a fake TUI."""

from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest
import yaml

from core import config
from harnesses.tmux_send import pane_state as ps

ROOT = config.REPO_ROOT
SCRIPT = ROOT / "harnesses/tmux_send/tmux_send.sh"
CFG: dict = {}  # → pane_state DEFAULTS

RULE = "\x1b[37m" + "─" * 60 + "\x1b[39m"
DIM = "\x1b[2m\x1b[37m"
OFF = "\x1b[0m\x1b[39m"


def pane(box_line: str, above: str = "● Done. Tests pass.", below: str = "  ⏵⏵ bypass permissions on") -> str:
    return "\n".join([above, "", RULE, box_line, RULE, below, ""])


def test_empty_box_is_idle():
    assert ps.classify(pane("\x1b[39m❯\xa0"), CFG) == "idle"


def test_dim_autosuggestion_counts_as_empty():
    assert ps.classify(pane(f"\x1b[39m❯\xa0{DIM}run the tests again{OFF}"), CFG) == "idle"


def test_real_text_is_unsent():
    assert ps.classify(pane("\x1b[39m❯\xa0please also fix the"), CFG) == "unsent"


def test_placeholder_is_empty():
    assert ps.classify(pane('❯ Try "refactor the parser"'), CFG) == "idle"


def test_busy_turn_is_sendable():
    cap = pane("❯ ", above="✻ Working… (12s · esc to interrupt)")
    assert ps.classify(cap, CFG) == "busy"


def test_permission_prompt_is_blocked():
    cap = "\n".join(["Bash command: rm -rf build", "Do you want to proceed?", "❯ 1. Yes", "  2. No"])
    assert ps.classify(cap, CFG) == "blocked"


def test_no_box_is_unknown():
    assert ps.classify("user@gpu-node-1:~$ ", CFG) == "unknown"


def test_wrapped_unsent_text_across_lines():
    cap = "\n".join(["x", RULE, "❯ first line of a long", "  draft the user typed", RULE])
    assert ps.classify(cap, CFG) == "unsent"


def test_verify_states():
    msg = "From the manager: rerun eval with seed 3 and report"
    sent = pane("❯ ", above="> From the manager: rerun eval with\n  seed 3 and report\n✻ Working…")
    assert ps.verify(sent, msg, CFG) == "delivered"
    assert ps.verify(pane(f"❯ {msg}"), msg, CFG) == "in_box"
    assert ps.verify(pane("❯ [Pasted text #1 +3 lines]"), msg, CFG) == "pasted"
    assert ps.verify(pane("❯ "), msg, CFG) == "not_seen"


def test_script_syntax():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


# --- integration: fake TUI that draws a box and echoes submitted lines -------

FAKE_TUI = r"""
draw() { clear; for l in "${LOG[@]}"; do echo "$l"; done; echo
         printf '%.0s─' {1..50}; echo; echo '❯ '; printf '%.0s─' {1..50}; echo
         printf '\033[2A\033[2C'; }
LOG=("● ready")
while true; do draw; IFS= read -r line || exit; LOG+=("> $line" "● ok"); done
"""


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux not installed")
def test_send_to_fake_tui(tmp_path):
    cfg = yaml.safe_load((ROOT / "config.example.yaml").read_text())
    cfg.update(state_dir=str(tmp_path / "state"), log_dir=str(tmp_path / "logs"))
    cfg["tmux_send"] = {**(cfg.get("tmux_send") or {}), "settle_s": 0.3, "verify_wait_s": 0.7}
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True))
    (tmp_path / "tui.sh").write_text(FAKE_TUI)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("RROH_", "TMUX"))}
    env.update(RROH_CONFIG=str(tmp_path / "c.yaml"), TMUX_TMPDIR=str(tmp_path), LANG="C.UTF-8")
    tmux = lambda *a: subprocess.run(["tmux", *a], env=env, capture_output=True, text=True)  # noqa: E731
    try:
        tmux("new-session", "-d", "-s", "fake", "-x", "100", "-y", "30", f"bash {tmp_path / 'tui.sh'}")
        time.sleep(1)
        r = subprocess.run(["bash", str(SCRIPT), "fake", "line one\nline two from the manager"],
                           env=env, capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "> line one line two from the manager" in tmux("capture-pane", "-p", "-t", "=fake:").stdout

        # user's half-typed text in the box → refuse
        tmux("send-keys", "-t", "=fake:", "-l", "my own draft")
        time.sleep(0.5)
        r = subprocess.run(["bash", str(SCRIPT), "fake", "hello"], env=env,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 2 and "unsent" in r.stderr
    finally:
        tmux("kill-server")
