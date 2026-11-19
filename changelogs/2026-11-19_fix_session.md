# 2026-11-19 — fix session (re-audit R1–R7)

**Agent:** fix · **Backend:** claude (claude-opus-5-5)
**Task:** fix re-audit findings R1–R7 (`~/scratch/rro-harness/REAUDIT_2026-11-18.md`)
**Status:** completed

## Commits
- `4a2caf7` Redact bot token and bearer from all log records (R1)
- `1944f0c` Close rworker allowlist bypasses and tighten example globs (R2)
- `2572ff9` Make runtime files owner-only (R3)
- `d83fa50` Bind a component on the missing-config.yaml warning (R4)
- `f61fa2e` Fill an empty BRIDGE_TOKEN line in place and create .env as 0600 (R5)
- `33bc42e` Note that the user allowlist does not apply to channel posts (R6)
- `8d051ea` Add untrusted-input rules to the subagent briefing template (R7)

## Files
- Modified: `core/log.py`, `core/bridge.py`, `core/config.py`, `core/store.py`, `core/manager_loop.py`,
  `core/start.sh`, `core/lib.sh`, `harnesses/tgwrap/tgwrap.py`, `harnesses/remote_worker/rworker.py`,
  `harnesses/remote_worker/README.md`, `harnesses/deploy_agent/briefing_template.md`, `config.example.yaml`,
  `README.md`, `.env.example`, `tests/test_remote_worker.py`, `tests/test_core_config.py`, `tests/test_deploy_agent.py`
- Created: `tests/test_log_redaction.py`, `tests/test_file_modes.py`

## Verification
- `uv run pytest -q`: 270 passed (247 before).
- `scripts/scrub_check.sh` clean; `gitleaks git` and `gitleaks dir` no leaks; new commits use the noreply identity.
- Spot checks in `~/scratch/rro-harness/fix2/`: log file shows `bot<redacted>`; DB dir 0700, DB 0600 under the bridge umask.

## Residual risk / notes
Per-finding detail in `~/scratch/rro-harness/FIX_2026-11-18.md`. Main points: trailing-`*` allowlist
globs still accept arbitrary flags (documented; the allowlist is not a security boundary); logs written
before this fix may still contain a token; commands with quotes/globs (e.g. `du -sh *`) now need approval.

No push: the repo has no remote, per the task.
