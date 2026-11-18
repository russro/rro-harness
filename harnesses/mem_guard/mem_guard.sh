#!/usr/bin/env bash
# mem_guard.sh — RAM caps for agent process trees (systemd user slice + per-agent scope).
#
#   mem_guard.sh setup [--dry-run]                       # once per machine
#   mem_guard.sh run [--max 32G] [--min-free 30] [--name exp1] -- cmd args...
#   mem_guard.sh status
#
# Prefix agent launches with it, e.g. in a deploy script:
#   "$RROH_ROOT/harnesses/mem_guard/mem_guard.sh" run --name "$session" -- claude -p "$prompt"
# Logic lives in mem_guard.py; this wrapper keeps the caller's cwd and finds the repo venv.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
exec uv run --quiet --project "$ROOT" python "$ROOT/harnesses/mem_guard/mem_guard.py" "$@"
