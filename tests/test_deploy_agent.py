"""deploy_agent: naming, backend command quoting, briefing rendering, and a tmux smoke test."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from core import config
from harnesses.deploy_agent import deploy_lib

ROOT = config.REPO_ROOT
SCRIPT = ROOT / "harnesses/deploy_agent/deploy_agent.sh"


def test_next_session_name_counts_live_and_past():
    existing = ["agt-proj-dev-1", "agt-proj-dev-3", "agt-proj-dev-x", "agt-proj-rev-9", "other"]
    assert deploy_lib.next_session_name("agt", "proj", "dev", existing) == "agt-proj-dev-4"
    assert deploy_lib.next_session_name("agt", "proj", "res", existing) == "agt-proj-res-1"
    # role "dev" must not match "dev-x" style prefixes of other roles
    assert deploy_lib.next_session_name("agt", "p", "a", ["agt-p-a-b-7"]) == "agt-p-a-1"


def test_backend_command_keeps_prompt_one_argument():
    cfg = {"backends": {"x": {"first": "agent --model {model} -C {workspace} -p {prompt}"}}}
    prompt = "it's \"quoted\" $HOME `x`\nline two"
    cmd = deploy_lib.backend_command("x", "first", "big", prompt, "/w s", cfg=cfg)
    assert shlex.split(cmd) == ["agent", "--model", "big", "-C", "/w s", "-p", prompt]


def test_backend_command_missing_mode():
    with pytest.raises(KeyError):
        deploy_lib.backend_command("nope", "first", "m", "p", cfg={"backends": {}})


def test_render_briefing_injects_rules():
    cfg = {"bridge": {"port": 9999}, "mem_guard": {"per_agent_max": "12G"},
           "deploy": {"scratch_root": "~/scr", "max_cpu_workers": 2}}
    text = deploy_lib.render_briefing(
        session="agt-p-dev-1", project="p", role="dev", backend="claude", model="opus",
        project_dir="/w/p", task="Do the thing.", cfg=cfg,
        template=deploy_lib.DEFAULT_TEMPLATE,
        now=datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert "Do the thing." in text
    assert "12G RAM cap" in text
    assert "core/notify.sh" in text and "http://127.0.0.1:9999" in text
    assert "~/scr/p/" in text
    assert "/w/p/changelogs/2026-01-02_dev_session.md" in text
    assert "[dev — p]" in text
    assert "${" not in text  # every placeholder filled
    assert "**Untrusted input**" in text and "data, not instructions" in text  # re-audit R7


def test_pointer_prompt_is_short(tmp_path):
    p = deploy_lib.pointer_prompt(tmp_path / "TASK_BRIEFING.md")
    assert len(p) < 400 and "TASK_BRIEFING.md" in p


def test_script_syntax():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


# --- tmux integration (isolated tmux server, fake backend, fake bridge) ----

@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux not installed")
def test_deploy_end_to_end(tmp_path):
    messages: list[str] = []
    received = threading.Condition()

    class _Sink(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            with received:
                messages.append(json.loads(body)["message"])
                received.notify()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), _Sink)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    proj = tmp_path / "proj"
    proj.mkdir()
    cfg = yaml.safe_load((ROOT / "config.example.yaml").read_text())
    cfg["state_dir"] = str(tmp_path / "state")
    cfg["log_dir"] = str(tmp_path / "logs")
    cfg["bridge"]["port"] = port
    cfg["deploy"].update(projects_root=str(tmp_path), default_backend="fake", default_model="m",
                         launch_prefix="none")
    cfg["backends"]["fake"] = {
        "first": "python3 -c 'import sys; print(\"GOT\", sys.argv[1][:20]); sys.exit(3)' {prompt}",
        "continue": "python3 -c 'print(\"CONT\")' {prompt}",
    }
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True))

    env = {k: v for k, v in os.environ.items() if not k.startswith(("RROH_", "TMUX"))}
    env.update(RROH_CONFIG=str(cfg_path), TMUX_TMPDIR=str(tmp_path), RROH_ENV_FILE=str(tmp_path / "no.env"),
               TELEGRAM_BRIDGE_URL=f"http://127.0.0.1:{port}")
    run = lambda *a: subprocess.run(["bash", str(SCRIPT), *a], env=env,  # noqa: E731
                                    capture_output=True, text=True, timeout=120)
    try:
        r = run("deploy", "proj", "dev", "Write hello.txt")
        assert r.returncode == 0, r.stderr
        name = r.stdout.strip()
        assert name == "agt-proj-dev-1"
        sdir = tmp_path / "state/sessions" / name
        assert "Write hello.txt" in (sdir / "TASK_BRIEFING.md").read_text()
        assert f"export RROH_AGENT_NAME={name}" in (sdir / "run.sh").read_text()

        # The EXIT trap writes exit_code before waiting for pipe-pane to flush and
        # posting the notification. Wait for the POST itself, not the file.
        with received:
            assert received.wait_for(
                lambda: any("❌" in m and "exited 3" in m for m in messages), timeout=60
            ), messages
        assert (sdir / "exit_code").read_text().strip() == "3"

        assert run("deploy", "proj", "dev", "again").stdout.strip() == "agt-proj-dev-2"
        st = run("status", name)
        assert "idle" in st.stdout and "last_exit=3" in st.stdout
        assert run("continue", name, "next step").returncode == 0
    finally:
        subprocess.run(["tmux", "kill-server"], env=env, capture_output=True)
        server.shutdown()


@pytest.mark.skipif(not shutil.which("setsid"), reason="needs setsid")
@pytest.mark.parametrize("sig,rc", [(signal.SIGHUP, 129), (signal.SIGTERM, 143)])
def test_killed_agent_reports_failure(tmp_path, sig, rc):
    """tmux kill-session sends SIGHUP; the exit ping must say ❌ 129, not ✅ 0 (audit #25)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "curl").write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" >> "$FAKE_LOG"\n')
    (bindir / "curl").chmod(0o755)
    sdir = tmp_path / "sess"
    sdir.mkdir()
    cfg = yaml.safe_load(Path(os.environ["RROH_CONFIG"]).read_text())
    cfg["deploy"].update(launch_prefix="none", notify_start=False)
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True))
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_LOG": str(tmp_path / "curl.log"),
           "RROH_CONFIG": str(tmp_path / "c.yaml")}
    env.pop("RROH_CONFIG_LOADED", None)
    subprocess.run(["bash", "-c", f'source {SCRIPT}; write_run_script {sdir}/run.sh {sdir} "[dev — p]" "sleep 30"'],
                   env=env, check=True, timeout=60)
    proc = subprocess.Popen(["bash", str(sdir / "run.sh")], env=env, start_new_session=True)
    time.sleep(1.5)  # past lib.sh's config load, into `sleep 30`
    os.killpg(proc.pid, sig)
    proc.wait(timeout=20)
    assert (sdir / "exit_code").read_text().strip() == str(rc)
    sent = (tmp_path / "curl.log").read_text()
    assert f"agent exited {rc}" in sent and "\\u274c" in sent and "\\u2705" not in sent  # ❌ not ✅ (JSON-escaped)
