"""harnesses/standup_push/databases.py: copies of live databases, and a real restore with restic if it is installed."""
import shutil
import sqlite3
import subprocess

import pytest

from core import config
from harnesses.standup_push import databases as d


@pytest.fixture
def live(tmp_path):
    con = sqlite3.connect(tmp_path / "live.db")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES ('only in the wal')")
    con.commit()
    yield tmp_path / "live.db", tmp_path / "copies"
    con.close()


def test_a_copy_has_the_latest_writes(live):
    src, folder = live
    assert d.copy_all([str(src.parent / "*.db")], folder) == {str(src): "ok"}
    copy = folder / str(src).lstrip("/")
    assert sqlite3.connect(copy).execute("SELECT x FROM t").fetchall() == [("only in the wal",)]


def test_a_broken_database_is_named_and_the_last_good_copy_stays(live):
    src, folder = live
    other = src.parent / "other.db"
    sqlite3.connect(other).execute("CREATE TABLE t (x)")
    d.copy_all([str(other)], folder)
    copy = folder / str(other).lstrip("/")
    good = copy.read_bytes()
    other.write_bytes(b"this is not a database" * 100)
    result = d.copy_all([str(src), str(other)], folder)
    assert result[str(src)] == "ok" and result[str(other)] != "ok" and copy.read_bytes() == good


@pytest.mark.skipif(not shutil.which("restic"), reason="restic is not installed")
def test_a_real_restore(live, tmp_path, monkeypatch):
    src, folder = live
    monkeypatch.setenv("RESTIC_REPOSITORY", str(tmp_path / "repo"))
    monkeypatch.setenv("RESTIC_PASSWORD", "made-up")
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(tmp_path / "cache"))
    config.path("state_dir").mkdir(parents=True, exist_ok=True)
    subprocess.run(["restic", "init"], check=True, capture_output=True)
    assert "restore" in d.drill(folder, "t")  # nothing in it yet
    d.copy_all([str(src)], folder)
    subprocess.run(["restic", "backup", "--tag", "t", str(folder)], check=True, capture_output=True)
    assert d.drill(folder, "t") == {str(src): "ok"}
