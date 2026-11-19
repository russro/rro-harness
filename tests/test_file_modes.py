"""R3: runtime dirs and files are owner-only."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from core import config
from core.manager_loop import pointer_prompt
from core.store import MessageStore

ROOT = Path(__file__).resolve().parent.parent


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_private_dir_creates_and_tightens(tmp_path):
    new = config.private_dir(tmp_path / "a" / "b")
    assert mode(new) == 0o700
    old = tmp_path / "old"
    old.mkdir(mode=0o775)
    old.chmod(0o775)
    config.private_dir(old)
    assert mode(old) == 0o700


def test_store_and_prompt_dirs_are_private(tmp_path):
    MessageStore(tmp_path / "bridge" / "m.db")
    assert mode(tmp_path / "bridge") == 0o700
    pointer_prompt("x" * 50, 10, tmp_path / "prompts")
    assert mode(tmp_path / "prompts") == 0o700


def test_lib_sh_sets_umask_and_private_dirs(tmp_path):
    env = {**os.environ, "RROH_CONFIG_LOADED": "1", "RROH_ENV_FILE": str(tmp_path / "no.env"),
           "RROH_LOG_DIR": str(tmp_path / "logs"), "RROH_STATE_DIR": str(tmp_path / "state")}
    out = subprocess.run(["bash", "-c", f"source {ROOT}/core/lib.sh && umask"], env=env,
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "0077"
    assert mode(tmp_path / "logs") == 0o700 and mode(tmp_path / "state") == 0o700


def test_start_sh_sets_umask():
    assert "umask 077" in (ROOT / "core" / "start.sh").read_text()


def test_log_file_owner_only_under_loose_umask(tmp_path):
    """Log files are 0600 even though core.log.setup runs before main() sets the umask."""
    code = (
        "import os; os.umask(0o002)\n"
        "from core import config, log\n"
        f"config.path = lambda key, default=None: __import__('pathlib').Path({str(tmp_path)!r})\n"
        "log.setup('modecheck').info('hi')\n"
    )
    subprocess.run(["uv", "run", "python", "-c", code], cwd=ROOT, check=True)
    assert mode(tmp_path / "modecheck.log") == 0o600
