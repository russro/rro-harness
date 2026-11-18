import os
import subprocess
import time

import pytest

from harnesses.repo_hygiene import hygiene as H


def sh(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "my-project"
    r.mkdir()
    sh(r, "init", "-q")
    for p, txt in {"src/a.py": "x", ".agent-sessions/s1.json": "{}", "nohup.out": "junk",
                   "logs/streams/run.jsonl": "{}", "TASK_BRIEFING.md": "task", "README.md": "hi"}.items():
        (r / p).parent.mkdir(parents=True, exist_ok=True)
        (r / p).write_text(txt)
    sh(r, "add", "-A")
    sh(r, "commit", "-qm", "init")
    return r


def test_flags_tracked_artifacts(repo):
    cfg = H.settings({})
    bad = H.tracked_artifacts(repo, cfg["bad_patterns"])
    assert sorted(bad) == [".agent-sessions/s1.json", "logs/streams/run.jsonl", "nohup.out"]
    assert H.tracked_artifacts(repo, cfg["warn_patterns"]) == ["TASK_BRIEFING.md"]
    status, lines = H.check([repo], cfg)
    assert status == 1
    assert lines[0].startswith("FAIL my-project: 3 tracked")
    assert any(ln.startswith("WARN my-project") for ln in lines)


def test_clean_after_untrack_and_fix_ignore(repo):
    cfg = H.settings({})
    sh(repo, "rm", "-rq", "--cached", ".agent-sessions", "nohup.out", "logs/streams")
    status, lines = H.check([repo], cfg, fix=True)
    assert status == 0
    assert any(ln.startswith("FIXED my-project") for ln in lines)
    gi = (repo / ".gitignore").read_text()
    assert ".agent-sessions/" in gi and "nohup.out" in gi
    # second run adds nothing
    assert H.fix_ignore(repo, cfg["ignore_lines"]) == []
    # after ignoring, the artifacts no longer show as untracked
    d = H.dirty(repo, 24)
    assert [p for p, _ in d.untracked] == [".gitignore"]


def test_dirty_report_stale_vs_fresh(repo):
    (repo / "src/a.py").write_text("edited")
    (repo / "README.md").write_text("edited")
    old = time.time() - 48 * 3600
    os.utime(repo / "src/a.py", (old, old))
    (repo / "notes.txt").write_text("new")
    d = H.dirty(repo, 24, rules=[["src/*", "dev-agent"]])
    assert d.stale == [("src/a.py", "dev-agent")]  # README edit is fresh → not reported
    assert ("notes.txt", "?") in d.untracked
    lines = H.format_dirty(d, 24)
    assert lines[0].startswith("DIRTY my-project: 1 modified >24h (dev-agent 1); 1 untracked")


def test_config_override():
    cfg = H.settings({"repo_hygiene": {"stale_hours": 6}})
    assert cfg["stale_hours"] == 6 and cfg["bad_patterns"] == H.DEFAULTS["bad_patterns"]
