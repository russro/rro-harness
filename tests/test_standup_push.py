import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from harnesses.standup_push import backup_guard as G
from harnesses.standup_push import standup as S

ROOT = Path(__file__).resolve().parent.parent
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV}).stdout


# --------------------------------------------------------------- backup guard

S_GUARD = {**G.DEFAULTS, "max_files_gone": 2, "max_gb_gone": 1, "file_shrink_min_mb": 0}


def test_guard_compare_rules():
    prev = {"/a": 100, "/b": 100, "/c": 100, "/d": 1000}
    assert G.compare(prev, dict(prev), S_GUARD)["status"] == "ok"
    v = G.compare(prev, {"/d": 1000, "/a": 100}, S_GUARD)          # 2 gone: at limit, total drop 15%
    assert v["status"] == "ok" and v["files_gone"] == 2
    v = G.compare(prev, {"/d": 1000}, S_GUARD)                     # 3 gone > 2
    assert v["status"] == "ALERT"
    v = G.compare(prev, {**prev, "/d": 0}, S_GUARD)                # truncated to zero
    assert v["status"] == "ALERT" and v["truncated_to_zero"] == 1
    v = G.compare(prev, {**prev, "/d": 500}, {**S_GUARD, "max_shrink_pct": 20})  # total -38%
    assert v["status"] == "ALERT" and v["total_drop_pct"] > 20


def test_guard_run_baseline_then_alert(tmp_path):
    data, mdir = tmp_path / "data", tmp_path / "manifests"
    (data / ".venv").mkdir(parents=True)
    (data / ".venv/huge").write_bytes(b"x" * 10)       # skipped dir
    big = data / "results.csv"
    big.write_bytes(b"x" * 4096)
    rc, v = G.run([data], mdir, S_GUARD)
    assert rc == 0 and v == {"status": "baseline", "files": 1, "bytes": 4096}
    rc, v = G.run([data], mdir, S_GUARD)
    assert rc == 0 and v["status"] == "ok"
    big.write_bytes(b"")                                 # an agent truncated it
    rc, v = G.run([data], mdir, S_GUARD)
    assert rc == 3 and v["examples_shrunk"] == [str(big)]
    assert len(list(mdir.glob("manifest_*"))) == 3


def test_guard_dry_run_keeps_baseline(tmp_path):
    data, mdir = tmp_path / "data", tmp_path / "manifests"
    data.mkdir()
    big = data / "results.csv"
    big.write_bytes(b"x" * 4096)
    G.run([data], mdir, S_GUARD)
    big.write_bytes(b"")
    assert G.run([data], mdir, S_GUARD, save=False)[0] == 3
    assert len(list(mdir.glob("manifest_*"))) == 1  # rehearsal wrote nothing
    assert G.run([data], mdir, S_GUARD)[0] == 3     # the real run still sees the truncation


# --------------------------------------------------------------- standup


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "my-project"
    r.mkdir()
    git(r, "init", "-q")
    (r / "a.py").write_text("x")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "feat: first thing")
    return r


def test_standup_assemble(repo, tmp_path):
    todo = tmp_path / "TODO.md"
    todo.write_text("# TODO\n- [ ] ship it\n- [ ] write tests\n")
    s = {**S.DEFAULTS, "todo_files": [str(todo)], "disk_paths": [str(tmp_path)], "disk_min_free_gb": 10**9}
    text = S.assemble([repo], s, "rroh-test-none", "2026-01-01")
    assert "my-project: 1 commits; feat: first thing" in text
    assert "## Running agents\n- none" in text
    assert "OK: no tracked agent artifacts in 1 repos" in text
    assert "- [ ] ship it" in text
    assert "⚠️ " in text.split("## Disk")[1]               # below the (absurd) threshold


# --------------------------------------------------------------- push.sh


@pytest.mark.skipif(not shutil.which("git") or not shutil.which("uv"), reason="needs git + uv")
def test_push_script_chunked_commits_and_hygiene_gate(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    work = tmp_path / "projects"
    work.mkdir()
    good, bad = work / "good", work / "bad"
    for r in (good, bad):
        subprocess.run(["git", "clone", "-q", str(remote), str(r)], check=True, capture_output=True)
        (r / "README.md").write_text("x")
        git(r, "add", "-A")
        git(r, "commit", "-qm", "init")
    git(good, "push", "-q", "origin", "HEAD")
    for p in ("src/a.py", "src/b.py", "docs/x.md", "notes.log", ".env"):
        (good / p).parent.mkdir(parents=True, exist_ok=True)
        (good / p).write_text("y")
    (bad / "nohup.out").write_text("junk")
    git(bad, "add", "-A")
    git(bad, "commit", "-qm", "oops")

    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"state_dir": str(tmp_path / "state"), "log_dir": str(tmp_path / "logs"),
                                   "deploy": {"session_prefix": "rroh-test-none"}}))
    env = {**os.environ, **GIT_ENV, "RROH_CONFIG": str(cfg), "TELEGRAM_BRIDGE_URL": "http://127.0.0.1:9"}
    env.pop("RROH_CONFIG_LOADED", None)
    r = subprocess.run(["bash", str(ROOT / "harnesses/standup_push/push.sh"), "--auto-commit", "--no-backup",
                        str(good), str(bad)], capture_output=True, text=True, env=env, cwd=ROOT, timeout=120)
    out = r.stdout + r.stderr
    subjects = git(good, "log", "--format=%s").splitlines()
    assert "chore: update src (2 files)" in subjects and "chore: update docs (1 files)" in subjects
    assert "?? .env" in git(good, "status", "--porcelain") and "notes.log" in git(good, "status", "--porcelain")
    assert git(good, "rev-list", "--count", "@{u}..HEAD").strip() == "0", out   # pushed
    assert "❌ bad: tracked agent artifacts" in out
    log = (tmp_path / "logs/push.log").read_text()
    assert "✅ good: pushed 2" in log
