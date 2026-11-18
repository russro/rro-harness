"""Pre-backup guard: detect mass deletion and truncation since the last run.

    uv run python -m harnesses.standup_push.backup_guard [root ...]   (default: backup_restic.paths)

Walks the roots, writes a gzipped manifest {path: size}, compares it with the previous
one and prints a one-line JSON verdict. Exit 0 = ok/baseline, 3 = alert.

It never touches anything but its own manifests, and an alert does not stop the
backup: restic snapshots are immutable, so tonight's snapshot records the damage while
earlier ones still hold the good data. The alert is what makes someone restore before
retention ages the good snapshots out, so the backup script skips `forget` on alert nights.
"""

from __future__ import annotations

import gzip
import json
import os
import sys
import time
from pathlib import Path

from core import config

DEFAULTS = {
    "max_files_gone": 2000,
    "max_gb_gone": 5,
    "max_shrink_pct": 20,         # total bytes under the roots dropped by more than this
    "file_shrink_min_mb": 1,      # per-file check only for files at least this big
    "file_shrink_ratio": 0.10,    # ... that are now <= 10% of their old size
    "keep_manifests": 30,
    "skip_dirs": [".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache",
                  ".ruff_cache", ".cache"],
    "manifest_dir": None,         # default: <state_dir>/backup_guard
}


def settings(cfg: dict | None = None) -> dict:
    return {**DEFAULTS, **(config.get("backup_restic", {}, cfg) or {})}


def walk(roots: list[str | Path], skip_dirs: set[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for f in filenames:
                p = os.path.join(dirpath, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if not os.path.islink(p):
                    out[p] = st.st_size
    return out


def compare(prev: dict[str, int], now: dict[str, int], s: dict) -> dict:
    gone = [p for p in prev if p not in now]
    gone_bytes = sum(prev[p] for p in gone)
    min_b = s["file_shrink_min_mb"] * 1024**2
    shrunk = [p for p, b in prev.items() if p in now and b >= min_b and now[p] <= b * s["file_shrink_ratio"]]
    prev_total, now_total = sum(prev.values()), sum(now.values())
    total_drop_pct = 100 * (prev_total - now_total) / prev_total if prev_total else 0.0
    alert = (len(gone) > s["max_files_gone"] or gone_bytes > s["max_gb_gone"] * 1024**3
             or bool(shrunk) or total_drop_pct > s["max_shrink_pct"])
    by_dir: dict[str, int] = {}
    for p in gone:
        d = str(Path(p).parent)
        by_dir[d] = by_dir.get(d, 0) + 1
    return {
        "status": "ALERT" if alert else "ok",
        "files": len(now), "files_gone": len(gone), "gb_gone": round(gone_bytes / 1024**3, 2),
        "total_drop_pct": round(total_drop_pct, 1),
        "shrunk_over_90pct": len(shrunk), "truncated_to_zero": sum(now[p] == 0 for p in shrunk),
        "examples_shrunk": shrunk[:5],
        "gone_by_dir": sorted(by_dir.items(), key=lambda x: -x[1])[:5],
    }


def run(roots: list[str | Path], mdir: Path, s: dict, save: bool = True) -> tuple[int, dict]:
    """Compare the current tree with the last manifest. save=False (dry runs) compares
    without writing a manifest, so a rehearsal never moves the baseline."""
    mdir.mkdir(parents=True, exist_ok=True)
    now = walk(roots, set(s["skip_dirs"]))
    prev_files = sorted(mdir.glob("manifest_*.json.gz"))
    if save:
        stamp = f"{time.strftime('%Y%m%dT%H%M%S')}_{time.time_ns()}"  # sortable, unique within a second
        with gzip.open(mdir / f"manifest_{stamp}.json.gz", "wt") as fh:
            json.dump(now, fh)
        for old in sorted(mdir.glob("manifest_*.json.gz"))[:-s["keep_manifests"]]:
            old.unlink()
    if not prev_files:
        return 0, {"status": "baseline", "files": len(now), "bytes": sum(now.values())}
    with gzip.open(prev_files[-1], "rt") as fh:
        prev = json.load(fh)
    verdict = compare(prev, now, s) | {"compared_with": prev_files[-1].name}
    return (3 if verdict["status"] == "ALERT" else 0), verdict


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    save = "--no-save" not in argv
    argv = [a for a in argv if a != "--no-save"]
    s = settings()
    roots = argv or [str(config.resolve_path(p)) for p in config.get("backup_restic.paths", [])]
    mdir = config.resolve_path(s["manifest_dir"]) if s["manifest_dir"] else config.path("state_dir") / "backup_guard"
    rc, verdict = run(roots, mdir, s, save=save)
    print(json.dumps(verdict))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
