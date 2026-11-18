"""mem_guard: size parsing, unit/argv rendering, meminfo + cgroup status parsing. No systemd calls."""

import shutil
import subprocess

import pytest

from harnesses.mem_guard.mem_guard import (
    check_caps,
    clean_env,
    fmt_size,
    mem_available_gb,
    parse_size,
    scope_name,
    slice_unit,
    status_lines,
    systemd_run_argv,
)

G = 1024**3


@pytest.mark.parametrize(
    "s,n",
    [("48G", 48 * G), ("48g", 48 * G), ("48GB", 48 * G), ("48GiB", 48 * G), ("512M", 512 * 1024**2),
     ("1.5T", int(1.5 * 1024**4)), ("1024", 1024), (" 2K ", 2048), (4096, 4096)],
)
def test_parse_size(s, n):
    assert parse_size(s) == n


@pytest.mark.parametrize("s", ["infinity", "max", "Infinity"])
def test_parse_size_unlimited(s):
    assert parse_size(s) is None


@pytest.mark.parametrize("s", ["", "G", "48X", "-1G", "0", "0G", "48 gigs", "50%", 0])
def test_parse_size_bad(s):
    with pytest.raises(ValueError):
        parse_size(s)


def test_fmt_size():
    assert fmt_size(48 * G) == "48.0G"
    assert fmt_size(None) == "max"
    assert fmt_size(500) == "500B"


def test_check_caps():
    assert check_caps("90G", "48G") == (90 * G, 48 * G)
    assert check_caps("infinity", "48G") == (None, 48 * G)
    with pytest.raises(ValueError, match="exceeds"):
        check_caps("40G", "48G")
    with pytest.raises(ValueError):
        check_caps("90G", "infinity")


def test_slice_unit():
    u = slice_unit("90G")
    assert "[Slice]" in u and "MemoryMax=90G" in u and "MemorySwapMax=0" in u
    with pytest.raises(ValueError):
        slice_unit("ninety")


def test_scope_name_sanitized():
    n = scope_name("agt my/project:exp#1", pid=42, ts=7)
    assert n == "mg-agt-my-project-exp-1-7-42"
    assert scope_name("///", pid=1, ts=1) == "mg-job-1-1"


def test_systemd_run_argv():
    argv = systemd_run_argv(["claude", "-p", "hi there"], "agents.slice", "32G", "mg-x-1-2")
    assert argv[:3] == ["systemd-run", "--user", "--scope"]
    assert "--slice=agents.slice" in argv and "--unit=mg-x-1-2" in argv
    assert argv[argv.index("-p") + 1] == "MemoryMax=32G"
    assert argv[argv.index("--") + 1 :] == ["claude", "-p", "hi there"]
    with pytest.raises(ValueError):
        systemd_run_argv(["x"], "agents.slice", "lots", "u")


def test_mem_available_gb():
    meminfo = "MemTotal:       131072000 kB\nMemFree:  1000 kB\nMemAvailable:   31457280 kB\n"
    assert mem_available_gb(meminfo) == 30.0
    with pytest.raises(ValueError):
        mem_available_gb("MemTotal: 1 kB\n")


def test_clean_env_strips_uv_venv():
    env = {"PATH": "/repo/.venv/bin:/usr/bin:/bin", "VIRTUAL_ENV": "/repo/.venv", "UV_RUN_RECURSION_DEPTH": "1", "HOME": "/h"}
    out = clean_env(env, "/repo/.venv")
    assert out == {"PATH": "/usr/bin:/bin", "HOME": "/h"}


def _cg(d, current, mx="max", peak=None, oom=0, procs=()):
    d.mkdir(parents=True)
    (d / "memory.current").write_text(f"{current}\n")
    (d / "memory.max").write_text(f"{mx}\n")
    if peak is not None:
        (d / "memory.peak").write_text(f"{peak}\n")
    (d / "memory.events").write_text(f"low 0\nhigh 0\nmax 3\noom {oom}\noom_kill {oom}\n")
    (d / "cgroup.procs").write_text("".join(f"{p}\n" for p in procs))


def test_status_lines_fake_cgroup(tmp_path):
    sl = tmp_path / "agents.slice"
    _cg(sl, 60 * G, 90 * G, oom=1)
    _cg(sl / "mg-small-1-1.scope", 2 * G, 48 * G, peak=3 * G, procs=[10])
    _cg(sl / "mg-big-1-2.scope", 58 * G, 48 * G, peak=47 * G, oom=1, procs=[11, 12, 13])
    lines = status_lines(sl)
    assert lines[0].startswith("agents.slice: 60.0G / 90.0G (67%)") and "oom_kills=1" in lines[0]
    assert "mg-big" in lines[1] and "procs=3" in lines[1] and "oom_kills=1" in lines[1]  # biggest first
    assert "mg-small" in lines[2] and "peak=3.0G" in lines[2]


def test_status_lines_missing_and_empty(tmp_path):
    assert "not found" in status_lines(tmp_path / "nope.slice")[0]
    _cg(tmp_path / "agents.slice", 0)
    assert "no running scopes" in status_lines(tmp_path / "agents.slice")[-1]


@pytest.mark.skipif(
    not shutil.which("systemd-run")
    or subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True).stdout.strip()
    not in ("running", "degraded"),
    reason="needs a live systemd --user",
)
def test_live_scope_cap(tmp_path):
    """Real scope: the child sees the MemoryMax we set. Uses the default user slice, not agents.slice."""
    r = subprocess.run(
        ["systemd-run", "--user", "--scope", "--quiet", "--collect", "-p", "MemoryMax=64M", "--",
         "sh", "-c", "cat /sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/memory.max"],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, r.stderr
    assert int(r.stdout.strip()) == 64 * 1024**2
