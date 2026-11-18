"""Host-RAM caps for agent process trees via a systemd user slice + transient scopes.

  slice  (mem_guard.slice, MemoryMax=mem_guard.total_max)   all agents together
  └─ scope per launched agent (MemoryMax=mem_guard.per_agent_max, swap off)

When one agent's tree passes its cap, the kernel OOM-kills inside that scope only. When all agents
together pass the slice cap, the kill stays inside the slice. The OS, the bridge and the manager
loop run outside it and keep their memory.

CLI (repo root; or use mem_guard.sh, which wraps this):
    python harnesses/mem_guard/mem_guard.py setup [--dry-run]      # write + load the slice unit
    python harnesses/mem_guard/mem_guard.py run [--max 32G] [--min-free 30] [--name exp1] [--strict] -- cmd args...
    python harnesses/mem_guard/mem_guard.py status
`run` exits 75 if MemAvailable is below --min-free GB (start gate), 2 on bad args.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import config  # noqa: E402

EX_TEMPFAIL = 75
_UNITS = {"": 1, "B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


# ---------------------------------------------------------------- pure helpers (tested)


def parse_size(s: str | int) -> int | None:
    """systemd-style size -> bytes. '48G', '512M', '1.5T', '48GB', '48GiB', 1024 -> int.
    'infinity' / 'max' -> None (no cap). Raises ValueError otherwise. Units are base 1024, as in systemd.
    """
    if isinstance(s, int):
        if s <= 0:
            raise ValueError("size must be > 0")
        return s
    t = str(s).strip()
    if t.lower() in ("infinity", "max"):
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGT]?)(?:I?B)?", t.upper())
    if not m:
        raise ValueError(f"bad size {s!r} (use e.g. 512M, 48G, 1.5T, infinity)")
    n = int(float(m.group(1)) * _UNITS[m.group(2)])
    if n <= 0:
        raise ValueError(f"size must be > 0: {s!r}")
    return n


def fmt_size(n: int | None) -> str:
    if n is None:
        return "max"
    for unit in ("T", "G", "M", "K"):
        if n >= _UNITS[unit]:
            return f"{n / _UNITS[unit]:.1f}{unit}"
    return f"{n}B"


def check_caps(total: str, per_agent: str) -> tuple[int | None, int | None]:
    """Parse both caps; a per-agent cap above the total cap is a config mistake."""
    t, p = parse_size(total), parse_size(per_agent)
    if t is not None and (p is None or p > t):
        raise ValueError(f"per_agent_max {per_agent} exceeds total_max {total}")
    return t, p


def slice_unit(total_max: str, description: str = "rro-harness agents (shared RAM budget)") -> str:
    parse_size(total_max)  # validate
    return (
        f"[Unit]\nDescription={description}\n\n"
        f"[Slice]\nMemoryAccounting=yes\nMemoryMax={total_max}\nMemorySwapMax=0\n"
    )


def scope_name(name: str, pid: int | None = None, ts: int | None = None) -> str:
    """Unit names allow [A-Za-z0-9:_.\\-]; keep it readable in `status`."""
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-.")[:60] or "job"
    return f"mg-{clean}-{ts if ts is not None else int(time.time())}-{pid if pid is not None else os.getpid()}"


def systemd_run_argv(cmd: list[str], slice_name: str, max_size: str, unit: str) -> list[str]:
    parse_size(max_size)
    return [
        "systemd-run", "--user", "--scope", "--quiet", "--collect",
        f"--slice={slice_name}", f"--unit={unit}",
        "-p", f"MemoryMax={max_size}", "-p", "MemorySwapMax=0",
        "--", *cmd,
    ]


def mem_available_gb(meminfo: str | None = None) -> float:
    text = meminfo if meminfo is not None else Path("/proc/meminfo").read_text()
    m = re.search(r"^MemAvailable:\s+(\d+)\s+kB", text, re.M)
    if not m:
        raise ValueError("MemAvailable not in /proc/meminfo")
    return int(m.group(1)) / 1024**2


@dataclass
class CgStat:
    name: str
    current: int
    peak: int | None
    max: int | None
    oom_kills: int
    procs: int


def _read_int(p: Path) -> int | None:
    try:
        v = p.read_text().strip()
    except OSError:
        return None
    return None if v == "max" else int(v)


def read_cgroup(path: Path) -> CgStat:
    events = {}
    try:
        for line in (path / "memory.events").read_text().splitlines():
            k, _, v = line.partition(" ")
            events[k] = int(v)
    except OSError:
        pass
    try:
        procs = len((path / "cgroup.procs").read_text().split())
    except OSError:
        procs = 0
    return CgStat(
        name=path.name,
        current=_read_int(path / "memory.current") or 0,
        peak=_read_int(path / "memory.peak"),
        max=_read_int(path / "memory.max"),
        oom_kills=events.get("oom_kill", 0),
        procs=procs,
    )


def status_lines(slice_dir: Path) -> list[str]:
    """Slice total + one line per child scope, biggest first."""
    if not slice_dir.is_dir():
        return [f"slice cgroup {slice_dir} not found (run `setup`, or nothing has run in it yet)"]
    s = read_cgroup(slice_dir)
    pct = f" ({100 * s.current / s.max:.0f}%)" if s.max else ""
    out = [f"{s.name}: {fmt_size(s.current)} / {fmt_size(s.max)}{pct}  oom_kills={s.oom_kills}"]
    kids = sorted((read_cgroup(d) for d in slice_dir.iterdir() if d.is_dir()), key=lambda c: -c.current)
    for c in kids:
        peak = f" peak={fmt_size(c.peak)}" if c.peak is not None else ""
        out.append(f"  {c.name:52} {fmt_size(c.current):>8} / {fmt_size(c.max):<7}{peak} procs={c.procs} oom_kills={c.oom_kills}")
    if not kids:
        out.append("  (no running scopes)")
    return out


# ---------------------------------------------------------------- systemd side effects


def systemd_user_ok() -> bool:
    if not shutil.which("systemctl") or not shutil.which("systemd-run"):
        return False
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    r = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True)
    # "degraded" still works: some unrelated user unit failed.
    return r.stdout.strip() in ("running", "degraded", "starting")


def slice_cgroup_dir(slice_name: str) -> Path:
    r = subprocess.run(
        ["systemctl", "--user", "show", "-p", "ControlGroup", "--value", slice_name],
        capture_output=True, text=True,
    )
    cg = r.stdout.strip()
    if cg:
        return Path("/sys/fs/cgroup") / cg.lstrip("/")
    uid = os.getuid()
    return Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/{slice_name}")


def clean_env(env: dict[str, str], venv: str) -> dict[str, str]:
    """Undo what `uv run` did to the environment so the agent doesn't inherit our venv."""
    env = {k: v for k, v in env.items() if k != "VIRTUAL_ENV" and not k.startswith("UV_RUN")}
    bindir = str(Path(venv) / "bin")
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if p != bindir)
    return env


def _cfg():
    return {
        "slice": config.get("mem_guard.slice", "agents.slice"),
        "total_max": str(config.get("mem_guard.total_max", "90G")),
        "per_agent_max": str(config.get("mem_guard.per_agent_max", "48G")),
        "min_free_gb": float(config.get("mem_guard.min_free_gb", 30)),
    }


def _log():
    from core.log import setup

    return setup("mem_guard")


def cmd_setup(c: dict, dry_run: bool) -> int:
    check_caps(c["total_max"], c["per_agent_max"])
    unit = slice_unit(c["total_max"])
    dest = Path("~/.config/systemd/user").expanduser() / c["slice"]
    if dry_run:
        print(f"# would write {dest}\n{unit}")
        return 0
    if not systemd_user_ok():
        print("systemd --user is not reachable; on a server run `loginctl enable-linger $USER` first")
        return 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(unit)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    # Apply to a slice that is already active too (daemon-reload alone doesn't change live limits).
    subprocess.run(["systemctl", "--user", "set-property", "--runtime", c["slice"],
                    f"MemoryMax={c['total_max']}", "MemorySwapMax=0"], check=False)
    print(f"wrote {dest} (MemoryMax={c['total_max']}); per-agent default {c['per_agent_max']}")
    return 0


def cmd_run(c: dict, a: argparse.Namespace) -> int:
    log = _log()
    max_size = a.max or c["per_agent_max"]
    check_caps(c["total_max"], max_size)
    min_free = c["min_free_gb"] if a.min_free is None else a.min_free
    avail = mem_available_gb()
    if avail < min_free:
        log.warning(f"[{a.name}] REFUSED: {avail:.0f}G available < {min_free:g}G floor")
        print(f"mem_guard: refused, {avail:.0f}G RAM available < {min_free:g}G", file=sys.stderr)
        return EX_TEMPFAIL
    if systemd_user_ok():
        argv = systemd_run_argv(a.cmd, c["slice"], max_size, scope_name(a.name))
        log.info(f"[{a.name}] start cap={max_size} avail={avail:.0f}G cmd={a.cmd[0]}")
        os.execvpe(argv[0], argv, clean_env(dict(os.environ), sys.prefix))
    if a.strict:
        log.error(f"[{a.name}] systemd --user unreachable and --strict: not starting")
        return 1
    log.warning(f"[{a.name}] systemd --user unreachable, running UNCAPPED")
    os.execvpe(a.cmd[0], a.cmd, clean_env(dict(os.environ), sys.prefix))
    return 0  # unreachable


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="sub", required=True)
    p = sub.add_parser("setup")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("run")
    p.add_argument("--max", help="per-agent cap (default mem_guard.per_agent_max)")
    p.add_argument("--min-free", type=float, help="refuse to start below this many GB available")
    p.add_argument("--name", default="job")
    p.add_argument("--strict", action="store_true", help="fail instead of running uncapped without systemd")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    sub.add_parser("status")
    a = ap.parse_args(argv)
    c = _cfg()
    try:
        if a.sub == "setup":
            return cmd_setup(c, a.dry_run)
        if a.sub == "run":
            if a.cmd and a.cmd[0] == "--":
                a.cmd = a.cmd[1:]
            if not a.cmd:
                ap.error("run needs a command after --")
            return cmd_run(c, a)
    except ValueError as e:
        print(f"mem_guard: {e}", file=sys.stderr)
        return 2
    if not systemd_user_ok():
        print("systemd --user not reachable")
        return 1
    print("\n".join(status_lines(slice_cgroup_dir(c["slice"]))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
