import json
import shutil
import subprocess
import time

import pytest

from harnesses.remote_worker import rworker as rw

ALLOW = ["uv run python scripts/*", "nvidia-smi*", "ls *"]


@pytest.mark.parametrize("cmd,ok", [
    ("uv run python scripts/eval.py --split val", True),
    ("nvidia-smi", True),
    ("ls   -la  data", True),                          # extra spaces are fine
    ("uv run python other/x.py", False),               # not on list
    ("uv run python scripts/a.py; rm -rf ~", False),   # deny pattern wins
    ("uv run python scripts/a.py && curl x", False),   # compound
    ("uv run python scripts/a.py > out.txt", False),   # redirect
    ("ls $(cat targets)", False),                      # substitution
    ("sudo nvidia-smi", False),
    ("git push origin main", False),
    # audit #6: newline/CR run a second command under bash -c
    ("ls x\nbash ~/evil.sh", False),
    ("ls x\rbash ~/evil.sh", False),
    ("ls\tx", False),
    ("uv run python scripts/../../evil.py", False),   # .. escapes the scripts/ glob
    ("uv run python scripts/a..b.py", True),          # dots inside a name are fine
    ("ls ..", False),
    # re-audit R2a: quoting/escapes/braces/globs that bash turns back into ".."
    ("uv run python scripts/'..'/'..'/evil.py", False),
    ('uv run python scripts/".."/x', False),
    ("uv run python scripts/.\\./x", False),
    ("uv run python scripts/{.,.}./x", False),
    ("uv run python scripts/.?/x", False),
    ("ls $HOME", False),
])
def test_approve(cmd, ok):
    assert rw.approve(cmd, ALLOW)[0] is ok


def test_custom_denylist_replaces_default():
    assert rw.approve("ls sudo-notes", ["ls *"], deny=[])[0] is True
    assert rw.approve("ls sudo-notes", ["ls *"])[0] is False
    # structural checks survive an empty denylist
    assert rw.approve("ls x\nbash evil.sh", ["ls *"], deny=[])[0] is False
    assert rw.approve("ls ../..", ["ls *"], deny=[])[0] is False


def test_parent_part_check_without_meta_filter():
    assert rw._has_parent_part("ls a/../b") and rw._has_parent_part("x --dir=..")
    assert not rw._has_parent_part("ls a..b/c")


@pytest.mark.parametrize("cmd", [
    "uv run pytest tests/test_x.py --basetemp=/home/u/precious",
    "uv run pytest tests/test_x.py --basetemp /home/u/precious",
    "nvidia-smi --query-gpu=name -f /home/u/.bashrc",
    "nvidia-smi --query-gpu=name --filename=/home/u/.bashrc",
])
def test_destructive_flags_denied(cmd):
    """re-audit R2b: allowed tools with flags that delete or truncate arbitrary paths."""
    assert rw.approve(cmd, ["uv run pytest tests/*", "nvidia-smi --query-gpu=*"])[0] is False


def test_example_allowlist_is_tight():
    from core import config
    allow = config.load(config.REPO_ROOT / "config.example.yaml")["remote_worker"]["allowlist"]
    assert rw.approve("uv run pytest -q", allow)[0] is True
    assert rw.approve("nvidia-smi", allow)[0] is True
    assert rw.approve("nvidia-smi --query-gpu=name,memory.used --format=csv", allow)[0] is True
    assert rw.approve("uv run pytest /abs/path/evil.py", allow)[0] is False
    assert rw.approve("nvidia-smi -q", allow)[0] is False


def test_git_log_output_denied():
    assert rw.approve("git log --oneline -n 5", ["git log --oneline*"])[0] is True
    assert rw.approve("git log --oneline --output=/home/u/.bashrc", ["git log --oneline*"])[0] is False


@pytest.mark.parametrize("out,state", [
    ("RUNNING\n", {"state": "running"}),
    ("0\n", {"state": "done", "exit_code": 0}),
    ("137\n", {"state": "failed", "exit_code": 137}),
    ("GONE\n", {"state": "lost"}),
    ("", {"state": "running"}),                     # exit_code file still empty
])
def test_parse_poll(out, state):
    assert rw.parse_poll(out) == state


def test_rpath():
    assert rw.rpath("~/projects/my project") == "\"$HOME\"'/projects/my project'"
    assert rw.rpath("/data/x") == "/data/x"


def test_transitions():
    j = {"id": "a", "state": "submitted"}
    assert rw.transition(j, "running")["state"] == "running"
    assert rw.transition(j, "submitted") is None
    assert rw.transition({"id": "a", "state": "done"}, "running") is None  # terminal is final


class FakeTransport:
    def __init__(self):
        self.states: dict[str, list[dict]] = {}
        self.fail_poll = False

    def submit(self, job):
        self.states[job["id"]] = [{"state": "running"}, {"state": "done", "exit_code": 0}]
        return {"remote_pid": "42"}

    def poll(self, job):
        if self.fail_poll:
            raise RuntimeError("ssh: connect timed out")
        seq = self.states[job["id"]]
        return dict(seq.pop(0) if len(seq) > 1 else seq[0])

    def fetch(self, job, dest, path):
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "out.log").write_text("ok\n")
        return [dest / "out.log"]


@pytest.fixture
def worker(tmp_path):
    sent = []
    w = rw.Worker(rw.Ledger(tmp_path / "jobs.jsonl"), FakeTransport(), ALLOW, notify=sent.append,
                  results_dir=tmp_path / "results")
    return w, sent


def test_lifecycle_notifies_once(worker):
    w, sent = worker
    job = w.submit("uv run python scripts/eval.py", "~/projects/my-project", title="eval")
    assert job["state"] == "submitted" and job["approval"].startswith("allowlist")
    assert w.refresh_open()[0]["state"] == "running"
    assert w.refresh_open()[0]["state"] == "done"
    assert w.refresh_open() == []                       # nothing open any more
    assert len(sent) == 1 and "eval: done, exit 0" in sent[0]
    final = w.ledger.get(job["id"][:10])
    assert final["notified"] is True and "finished" in final
    assert w.fetch(final)[0].read_text() == "ok\n"


def test_rejected_without_approval_and_manual_override(worker):
    w, _ = worker
    with pytest.raises(PermissionError, match="not on allowlist"):
        w.submit("bash train.sh", "~/x")
    rejected = [j for j in w.ledger.jobs().values() if j["state"] == "rejected"]
    assert len(rejected) == 1                             # rejections are recorded
    job = w.submit("bash train.sh", "~/x", approved_by="user")
    assert job["approval"] == "manual: user"


def test_poll_failure_keeps_state(worker):
    w, sent = worker
    job = w.submit("nvidia-smi", "~")
    w.t.fail_poll = True
    assert w.refresh(w.ledger.get(job["id"]))["state"] == "submitted"  # unreachable host != failed job
    assert sent == []


def test_ledger_latest_wins_and_skips_torn_lines(tmp_path):
    led = rw.Ledger(tmp_path / "j.jsonl")
    led.append({"id": "abc123", "state": "submitted", "title": "t"})
    with led.path.open("a") as f:
        f.write('{"id": "abc123", "sta')  # torn write
        f.write("\n")
    led.append({"id": "abc123", "state": "running", "title": "t"})
    assert led.get("abc")["state"] == "running"
    assert led.get("t")["id"] == "abc123"
    with pytest.raises(KeyError):
        led.get("zzz")


class LocalSSH(rw.SSHTransport):
    """Runs the exact remote scripts with local bash instead of ssh."""

    def _ssh(self, script):
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_ssh_scripts_end_to_end_locally(tmp_path):
    t = LocalSSH("unused", str(tmp_path / "jobs"))
    work = tmp_path / "work dir"
    work.mkdir()
    sent = []
    w = rw.Worker(rw.Ledger(tmp_path / "l.jsonl"), t, ["*"], deny=[], notify=sent.append)
    ok = w.submit("python3 -c 'print(123)'", str(work), approved_by="test")  # quotes need approval
    bad = w.submit("python3 -c 'import sys; sys.exit(3)'", str(work), approved_by="test")  # ';' needs approval
    deadline = time.time() + 10
    while time.time() < deadline and w.refresh_open():
        time.sleep(0.2)
    jobs = w.ledger.jobs()
    assert jobs[ok["id"]]["state"] == "done"
    assert jobs[bad["id"]]["state"] == "failed" and jobs[bad["id"]]["exit_code"] == 3
    assert (tmp_path / "jobs" / ok["id"] / "out.log").read_text().strip() == "123"
    assert len(sent) == 2


def test_cli_rejects_unapproved(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rw, "build_worker", lambda: rw.Worker(rw.Ledger(tmp_path / "j.jsonl"), FakeTransport(), ALLOW,
                                                              notify=lambda m: None))
    assert rw.main(["submit", "--cwd", "~", "--", "bash", "x.sh"]) == 4
    assert json.loads(capsys.readouterr().out)["error"] == "needs_approval"
    assert rw.main(["submit", "--cwd", "~", "--yes", "--", "bash", "x.sh"]) == 0


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("setsid") is None, reason="needs bash + setsid")
def test_cancel_kills_job_process_group(tmp_path):
    t = LocalSSH("unused", str(tmp_path / "jobs"))
    work = tmp_path / "w"
    work.mkdir()
    sent = []
    w = rw.Worker(rw.Ledger(tmp_path / "l.jsonl"), t, [], deny=[], notify=sent.append)
    grandchild = tmp_path / "gc.pid"
    cmd = (f"python3 -c \"import subprocess,time; p=subprocess.Popen(['sleep','30']); "
           f"open('{grandchild}','w').write(str(p.pid)); time.sleep(30)\"")
    job = w.submit(cmd, str(work), approved_by="test")
    deadline = time.time() + 10
    while time.time() < deadline and not (grandchild.exists() and grandchild.read_text()):
        time.sleep(0.1)
    gc_pid = int(grandchild.read_text())
    out = w.cancel(job)
    assert out["state"] == "cancelled" and out["notified"] is True
    deadline = time.time() + 5
    while time.time() < deadline and _alive(gc_pid):
        time.sleep(0.1)
    assert not _alive(gc_pid)  # the whole group died, not just the bash wrapper
    assert w.refresh_open() == [] and sent == []  # terminal: watch won't ping about it
    assert w.cancel(out)["state"] == "cancelled"  # cancelling a finished job is a no-op


def _alive(pid: int) -> bool:
    import os
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split(")")[-1].split()[0] != "Z"
    except FileNotFoundError:
        return False
