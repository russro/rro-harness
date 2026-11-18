"""supervisor: loop config, prompt assembly, DONE detection, and a full tick with a fake backend."""

from __future__ import annotations

import fcntl
import os
import subprocess
from datetime import datetime, timezone

import pytest
import yaml

from core import config
from harnesses.supervisor import supe

ROOT = config.REPO_ROOT
SCRIPT = ROOT / "harnesses/supervisor/supervisor.sh"


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "goals.md").write_text("# Goals\nShip expt1.")
    work = tmp_path / "work"
    work.mkdir()
    return {
        "state_dir": str(tmp_path / "state"),
        "log_dir": str(tmp_path / "logs"),
        "bridge": {"port": 1},
        "backends": {"fake": {"first": "python3 -c 'import sys; print(\"TICK\", sys.argv[1][:30]); sys.exit(int(open(\"rc\").read()))' {prompt}"}},
        "supervisor": {
            "defaults": {"backend": "fake", "model": "m", "timeout_min": 1, "usage_gate": False,
                         "remove_cron_on_done": False},
            "loops": {"demo": {"workdir": str(work), "prompt_file": str(tmp_path / "goals.md")}},
        },
    }


def test_loop_cfg_merges_defaults(cfg, tmp_path):
    lc = supe.loop_cfg("demo", cfg)
    assert lc["backend"] == "fake" and lc["timeout_min"] == 1 and lc["last_tick_lines"] == 40
    assert lc["state_file"] == tmp_path / "state/supervisor/demo/state.md"
    with pytest.raises(KeyError):
        supe.loop_cfg("missing", cfg)


def test_is_done(tmp_path):
    f = tmp_path / "s.md"
    assert not supe.is_done(f)
    f.write_text("# state\nDONE later")
    assert not supe.is_done(f)
    f.write_text("\n  DONE  \nall experiments read\n")
    assert supe.is_done(f)
    for not_done in ("DONE: all experiments read", "Done so far: 3 of 5 runs", "done", "DONE later"):
        f.write_text(not_done + "\n")
        assert not supe.is_done(f), not_done


def test_prompt_has_goals_state_last_tick_and_rules(cfg):
    lc = supe.loop_cfg("demo", cfg)
    assert "first tick" in supe.build_prompt("demo", lc)
    lc["loop_dir"].mkdir(parents=True)
    lc["state_file"].write_text("## Next\n- run expt2")
    log = lc["loop_dir"] / "t.log"
    log.write_text("\n".join(f"line {i}" for i in range(100)))
    supe.next_tick(lc["loop_dir"])
    supe.record(lc, 124, 3000, log)
    p = supe.build_prompt("demo", lc, now=datetime(2026, 1, 1, 12, tzinfo=timezone.utc))
    assert "Ship expt1." in p and "- run expt2" in p
    assert "TIMED OUT" in p and "line 99" in p and "line 59" not in p
    assert "Tick 1." in p and "Hard limit: 1 min" in p and "Never sleep" in p


def test_next_tick_counts(tmp_path):
    assert [supe.next_tick(tmp_path / "d") for _ in range(3)] == [1, 2, 3]


def test_script_syntax():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def _run(cfg, tmp_path, rc: int):
    (tmp_path / "work/rc").write_text(str(rc))
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(cfg))
    env = {k: v for k, v in os.environ.items() if not k.startswith("RROH_")}
    env.update(RROH_CONFIG=str(tmp_path / "c.yaml"), TELEGRAM_BRIDGE_URL="http://127.0.0.1:1")
    return subprocess.run(["bash", str(SCRIPT), "demo"], env=env, capture_output=True, text=True, timeout=180)


def test_full_tick_lock_and_done(cfg, tmp_path):
    loop = tmp_path / "state/supervisor/demo"
    r = _run(cfg, tmp_path, 0)
    assert r.returncode == 0, r.stderr
    assert (loop / "tick").read_text().strip() == "1"
    assert "TICK Read" in (loop / "tick_00001.log").read_text()
    assert "ok" in (loop / "last_tick.md").read_text()

    r = _run(cfg, tmp_path, 3)
    assert "FAILED rc=3" in (loop / "last_tick.md").read_text()
    assert "tick 2 end rc=3" in r.stderr

    # a tick in flight holds the lock → the next cron fire skips
    with open(loop / "lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        r = _run(cfg, tmp_path, 0)
    assert "previous tick still running" in r.stderr
    assert (loop / "tick").read_text().strip() == "2"

    (loop / "state.md").write_text("DONE\n")
    r = _run(cfg, tmp_path, 0)
    assert "DONE" in r.stderr and (loop / "tick").read_text().strip() == "2"
