"""Databases in the backup: consistent copies before it, and a trial restore that proves it works.

    uv run python -m harnesses.standup_push.databases copy     # restic_backup.sh does this every night
    uv run python -m harnesses.standup_push.databases drill    # by hand or once a month: restore the copies and check them

A live SQLite file can't simply be copied: recent writes sit in the -wal file next to it, and a file read in the middle
of a write is torn. SQLite's own backup function gives a complete copy. The copies lie under <state_dir>/db_copies, with
the full path of the original, and restores use those.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from core import config


def healthy(db: Path) -> str:
    """"ok", or what is wrong."""
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as e:
        return str(e)


def copy_one(src: Path, dest: Path) -> str:
    """"ok", or what went wrong. A copy that fails leaves the last good one in place."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        source, target = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30), sqlite3.connect(tmp)
        try:
            source.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")  # one file, without -wal and -shm next to it
        finally:
            target.close()
            source.close()
        if (state := healthy(tmp)) == "ok":
            os.replace(tmp, dest)
        return state
    except (sqlite3.Error, OSError) as e:
        return str(e)
    finally:
        tmp.unlink(missing_ok=True)


def copy_all(patterns: list[str], folder: Path) -> dict[str, str]:
    """Copy every database that matches; {path: "ok" or the problem}."""
    config.private_dir(folder)
    found = {os.path.realpath(p) for g in patterns for p in glob.glob(os.path.expanduser(g), recursive=True) if os.path.isfile(p)}
    return {p: copy_one(Path(p), folder / p.lstrip("/")) for p in sorted(found) if not Path(p).is_relative_to(folder.resolve())}


def drill(folder: Path, tag: str, restic: str = "restic") -> dict[str, str]:
    """Restore the copies out of the newest snapshot into a new folder and check each one."""
    tmp = Path(tempfile.mkdtemp(prefix="restore-drill-", dir=config.path("state_dir")))
    try:
        r = subprocess.run([restic, "restore", "latest", "--tag", tag, "--include", str(folder), "--target", str(tmp)],
                           capture_output=True, text=True)
        if r.returncode:
            return {"restore": (r.stderr or r.stdout).strip()[-300:]}
        root = tmp / str(folder).lstrip("/")
        result = {"/" + str(p.relative_to(root)): healthy(p) for p in sorted(root.rglob("*")) if p.is_file()}
        return result or {"restore": "there are no database copies in the newest snapshot"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(args: list[str]) -> int:
    if args not in (["copy"], ["drill"]):
        print(__doc__.strip())
        return 2
    config.load_dotenv()
    folder = config.path("state_dir").resolve() / "db_copies"
    if args == ["copy"]:
        result = copy_all(config.get("backup_restic.databases", []) or [], folder)
    else:
        os.environ.setdefault("RESTIC_REPOSITORY", config.get("backup_restic.repository", ""))
        result = drill(folder, config.get("backup_restic.tag", "rroh-backup"))
    bad = {k: v for k, v in result.items() if v != "ok"}
    print(json.dumps({"checked": len(result), "problems": bad}))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
