"""tgwrap: message format, exit-code passthrough, PID watching. No network: send() is patched."""

from __future__ import annotations

import subprocess
import sys
import types

import pytest

from harnesses.tgwrap import tgwrap


@pytest.fixture
def sent(monkeypatch):
    msgs: list[str] = []
    monkeypatch.setattr(tgwrap, "send", lambda text: msgs.append(text) or True)
    return msgs


def test_fmt_duration():
    assert tgwrap.fmt_duration(5) == "5s"
    assert tgwrap.fmt_duration(125) == "2m 5s"
    assert tgwrap.fmt_duration(3605) == "1h 0m 5s"


def test_exit_message_variants():
    ok = tgwrap.exit_message("job", "make", 0, 3, ["ignored\n"], host="h")
    assert ok.startswith("✅ [job] make exited 0 (3s)") and "Last lines" not in ok
    bad = tgwrap.exit_message("job", "make", 2, 3, ["boom\n"], host="h")
    assert bad.startswith("❌") and "boom" in bad
    unk = tgwrap.exit_message("job", "pid 5", None, 3, [], host="h")
    assert unk.startswith("❔") and "exit code unknown" in unk


def test_run_passes_exit_code_and_stderr_tail(sent):
    rc = tgwrap.main(["--label", "t", "--notify-start", "--",
                      sys.executable, "-c", "import sys; sys.stderr.write('bad thing\\n'); sys.exit(7)"])
    assert rc == 7
    assert sent[0].startswith("🚀 [t] started")
    assert sent[-1].startswith("❌ [t]") and "exited 7" in sent[-1] and "bad thing" in sent[-1]


def test_run_signal_death_maps_to_128_plus_n(sent):
    rc = tgwrap.main(["--", sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"])
    assert rc == 128 + 15


def test_no_command_is_usage_error(sent):
    assert tgwrap.main([]) == 2 and sent == []


def test_watch_local_pid_with_rc_file(sent, tmp_path):
    rc_file = tmp_path / "rc"
    log = tmp_path / "job.log"
    log.write_text("line1\nfailed here\n")
    proc = subprocess.Popen(["bash", "-c", f"sleep 0.5; echo 4 > {rc_file}"])
    out = tgwrap.main(["--pid", str(proc.pid), "--rc-file", str(rc_file), "--log", str(log),
                       "--poll", "0.1", "--label", "w"])
    proc.wait()
    assert out == 0
    assert "exited 4" in sent[-1] and "failed here" in sent[-1]


def test_watch_dead_pid_refuses(sent):
    proc = subprocess.Popen(["true"])
    proc.wait()
    assert tgwrap.main(["--pid", str(proc.pid)]) == 1


def test_remote_pid_alive_distinguishes_ssh_failure(monkeypatch):
    def fake_run(out):
        return lambda *a, **k: types.SimpleNamespace(stdout=out, returncode=0)
    monkeypatch.setattr(tgwrap.subprocess, "run", fake_run("ALIVE\n"))
    assert tgwrap.pid_alive(1, "user@gpu-node-1") is True
    monkeypatch.setattr(tgwrap.subprocess, "run", fake_run("GONE\n"))
    assert tgwrap.pid_alive(1, "user@gpu-node-1") is False
    monkeypatch.setattr(tgwrap.subprocess, "run", fake_run(""))  # ssh failed
    assert tgwrap.pid_alive(1, "user@gpu-node-1") is None
