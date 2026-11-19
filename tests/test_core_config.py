"""core/config.py, core/lib.sh and core/watchdog.sh: secrets precedence, bridge auth plumbing,
tmux handling (audit #4, #8, #14, #15, #16, #22, #26, #28)."""

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from loguru import logger

from core import bridge, config

ROOT = config.REPO_ROOT


# --- Python side -------------------------------------------------------------


def test_dotenv_wins_over_environment(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_TOKEN=from-dotenv\nEMPTY_KEY=\n# comment\n")
    monkeypatch.setenv("RROH_ENV_FILE", str(env))
    monkeypatch.setenv("TELEGRAM_TOKEN", "from-shell")
    monkeypatch.setenv("EMPTY_KEY", "kept")
    config.load_dotenv()
    assert os.environ["TELEGRAM_TOKEN"] == "from-dotenv"
    assert os.environ["EMPTY_KEY"] == "kept"  # an empty .env value doesn't clobber
    assert config.secret_source("TELEGRAM_TOKEN") == ".env"


def test_ensure_bridge_token(tmp_path):
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_TOKEN=x")  # no trailing newline
    assert config.ensure_bridge_token(env) is True
    token = config.parse_dotenv(env)["BRIDGE_TOKEN"]
    assert len(token) >= 32 and config.parse_dotenv(env)["TELEGRAM_TOKEN"] == "x"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert config.ensure_bridge_token(env) is False  # idempotent
    assert config.parse_dotenv(env)["BRIDGE_TOKEN"] == token


def test_ensure_bridge_token_fills_empty_line_and_fixes_mode(tmp_path):
    """re-audit R5: no duplicate BRIDGE_TOKEN line; new and existing .env end up 0600."""
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_TOKEN=x\nBRIDGE_TOKEN=\n# comment\n")
    env.chmod(0o664)
    assert config.ensure_bridge_token(env) is True
    lines = env.read_text().splitlines()
    assert sum(ln.startswith("BRIDGE_TOKEN=") for ln in lines) == 1 and lines[2] == "# comment"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    env.chmod(0o644)
    assert config.ensure_bridge_token(env) is False
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    fresh = tmp_path / "new.env"
    assert config.ensure_bridge_token(fresh) is True
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o600


def test_bridge_url_from_port(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BRIDGE_URL", raising=False)
    cfg = {"bridge": {"port": 9123}, "backup": {"port": 9124}}
    assert config.bridge_url(cfg=cfg) == "http://127.0.0.1:9123"
    assert config.bridge_url(backup=True, cfg=cfg) == "http://127.0.0.1:9124"
    monkeypatch.setenv("TELEGRAM_BRIDGE_URL", "http://127.0.0.1:7777/")
    assert config.bridge_url(cfg=cfg) == "http://127.0.0.1:7777"
    assert config.bridge_url(backup=True, cfg=cfg) == "http://127.0.0.1:9124"  # backup ignores the override


def test_bridge_refuses_to_start_without_token(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_TOKEN=t\nTELEGRAM_CHAT_ID=111\n")
    monkeypatch.setenv("RROH_ENV_FILE", str(env))
    monkeypatch.delenv("BRIDGE_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="BRIDGE_TOKEN"):
        bridge.Settings.from_config()


def test_bridge_settings_from_env(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_TOKEN=t\nTELEGRAM_CHAT_ID=111\nBRIDGE_TOKEN=b\n"
                   "TELEGRAM_ALLOWED_USER_IDS=7, 8\n")
    monkeypatch.setenv("RROH_ENV_FILE", str(env))
    for k in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "BRIDGE_TOKEN", "TELEGRAM_ALLOWED_USER_IDS"):
        monkeypatch.setenv(k, "shell-value-loses")
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        s = bridge.Settings.from_config()
    finally:
        logger.remove(sink)
    assert (s.token, s.api_token, s.allowed_user_ids) == ("t", "b", {7, 8})
    assert any("TELEGRAM_TOKEN from .env" in line for line in lines)


def test_missing_config_yaml_warns(tmp_path, monkeypatch):
    monkeypatch.delenv("RROH_CONFIG", raising=False)
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    config._warn_example.cache_clear()
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="WARNING")
    try:
        assert config.config_path() == tmp_path / "config.example.yaml"
    finally:
        logger.remove(sink)
    assert any("no config.yaml" in line for line in lines)


def test_missing_config_warning_formats_after_log_setup(tmp_path):
    """re-audit R4: the warning used to crash the component formatter with KeyError."""
    (tmp_path / "config.example.yaml").write_text(f"log_dir: {tmp_path / 'logs'}\n")
    code = (f"from pathlib import Path; from core import config, log; "
            f"config.REPO_ROOT = Path({str(tmp_path)!r}); log.setup('bridge')")
    env = {k: v for k, v in os.environ.items() if k != "RROH_CONFIG"}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "KeyError" not in r.stderr and "[config] no config.yaml" in r.stderr


def test_watchdog_session_exported():
    out = config.shell_exports(config.load(ROOT / "config.example.yaml"))
    assert "RROH_WATCHDOG_SESSION=mgr-watchdog" in out


# --- shell side: fakes for tmux and curl on PATH ---------------------------------

FAKE_TMUX = """#!/usr/bin/env bash
echo "tmux $*" >> "$FAKE_LOG"
"""
# health answers per $FAKE_HEALTH (ok | down | other); everything else succeeds.
FAKE_CURL = """#!/usr/bin/env bash
{ echo "curl $*"; [ -t 0 ] || sed 's/^/stdin: /'; } >> "$FAKE_LOG"
case "$*" in
  */api/health*)
    case "${FAKE_HEALTH:-ok}" in
      ok) echo '{"status":"ok","service":"rro-harness-bridge","port":8443}' ;;
      other) echo '{"status":"ok"}' ;;
      *) exit 7 ;;
    esac ;;
  */api/send*) printf '{"success":%s}\\n' "${FAKE_SEND_OK:-true}" ;;
esac
exit 0
"""


@pytest.fixture
def shell_env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("tmux", FAKE_TMUX), ("curl", FAKE_CURL)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    env_file = tmp_path / ".env"
    env_file.write_text("BRIDGE_TOKEN=s3cret-token\nTELEGRAM_TOKEN=123:tg-secret\n")
    state = tmp_path / "state"
    cfgfile = tmp_path / "c.yaml"
    cfg = yaml.safe_load(Path(os.environ["RROH_CONFIG"]).read_text())
    cfg.update(state_dir=str(state), log_dir=str(tmp_path / "logs"))
    cfg["watchdog"].update(backoff_base_s=0, stale_after_s=5)
    cfgfile.write_text(yaml.safe_dump(cfg, allow_unicode=True))
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_LOG": str(tmp_path / "calls.log"),
           "RROH_ENV_FILE": str(env_file), "RROH_CONFIG": str(cfgfile), "TELEGRAM_TOKEN": "shell-loses"}
    env.pop("RROH_CONFIG_LOADED", None)
    return env, tmp_path


def bash(script: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'source "{ROOT}/core/lib.sh"; {script}'], env=env,
                          capture_output=True, text=True, timeout=60)


def calls(tmp_path) -> str:
    log = tmp_path / "calls.log"
    return log.read_text() if log.exists() else ""


def test_lib_dotenv_wins_and_tmux_gets_no_secrets(shell_env):
    env, tmp = shell_env
    r = bash('echo "TOKEN=$TELEGRAM_TOKEN"; rroh_tmux_new mgr-x "sleep 1"', env)
    assert "TOKEN=123:tg-secret" in r.stdout  # .env beats the caller's environment, like Python
    log = calls(tmp)
    assert "tmux kill-session -t =mgr-x" in log  # exact match: never prefix-kills mgr-x-backup
    assert "new-session -d -s mgr-x" in log
    assert "tg-secret" not in log and "s3cret" not in log  # nothing secret on a tmux argv


def test_rroh_send_token_not_on_argv(shell_env):
    env, tmp = shell_env
    r = bash('rroh_send "hello" "" "" wake && echo SENT', env)
    assert "SENT" in r.stdout
    log = calls(tmp)
    curl_line = next(line for line in log.splitlines() if line.startswith("curl "))
    assert "s3cret" not in curl_line and "-H @-" in curl_line and '"wake": true' in curl_line
    assert "stdin: Authorization: Bearer s3cret-token" in log


def test_notify_script(shell_env):
    env, tmp = shell_env
    run = lambda **e: subprocess.run(["bash", str(ROOT / "core/notify.sh"), "[dev — p] hi"],  # noqa: E731
                                     env={**env, **e}, capture_output=True, text=True, timeout=60)
    assert run().returncode == 0 and "/api/send" in calls(tmp)
    r = run(FAKE_SEND_OK="false")  # bridge up, Telegram refused
    assert r.returncode == 1 and "refused" in r.stderr


def run_watchdog(env, **extra):
    return subprocess.run(["bash", str(ROOT / "core/watchdog.sh"), "--once"], env={**env, **extra},
                          capture_output=True, text=True, timeout=60)


def test_watchdog_restarts_dead_bridge(shell_env):
    env, tmp = shell_env
    r = run_watchdog(env, FAKE_HEALTH="down")
    assert r.returncode == 1
    assert "new-session -d -s mgr-bridge" in calls(tmp)


def test_watchdog_treats_foreign_service_as_down(shell_env):
    env, tmp = shell_env
    run_watchdog(env, FAKE_HEALTH="other")  # something else answers on the port
    assert "new-session -d -s mgr-bridge" in calls(tmp)


def test_watchdog_restarts_stale_manager(shell_env):
    env, tmp = shell_env
    hb = tmp / "state" / "manager_heartbeat"
    hb.parent.mkdir(parents=True, exist_ok=True)
    hb.touch()
    assert run_watchdog(env).returncode == 0  # fresh heartbeat: nothing to do
    assert "new-session" not in calls(tmp)
    old = time.time() - 600
    os.utime(hb, (old, old))
    assert run_watchdog(env).returncode == 1
    log = calls(tmp)
    assert "new-session -d -s mgr-manager" in log
    assert "watchdog: manager heartbeat stale" in log  # alert went out via the backup bridge
