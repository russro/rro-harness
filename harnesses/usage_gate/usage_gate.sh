#!/usr/bin/env bash
# usage_gate.sh — should an autonomous loop tick right now, given plan usage?
#
#   harnesses/usage_gate/usage_gate.sh [--pct 85] [--refresh]
#   exit 0 = ok to run, exit 1 = paused. One-line reason on stdout.
#
# In a cron'd supervisor:
#   "$RROH_ROOT/harnesses/usage_gate/usage_gate.sh" --pct 80 || exit 0
#
# Threshold: usage_gate.pause_at_pct (or --pct). Cache TTL: usage_gate.cache_ttl_s.
# Sends one Telegram note when the gate flips to paused and one when it clears, never per tick.
set -u
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/core/lib.sh"

reason=$(uv run --quiet --project "$RROH_ROOT" python "$RROH_ROOT/harnesses/usage_gate/usage_reader.py" check "$@" 2>>"$RROH_LOG_DIR/usage_gate.log")
rc=$?
if (( rc > 1 )); then
    # The reader itself crashed (not a pause decision). Don't wedge every loop on a bug here.
    reason="usage reader failed (rc=$rc), running anyway"
    rc=0
fi
echo "$reason"

flag="$RROH_STATE_DIR/usage_gate.paused"
# noclobber makes the create atomic: with several loops gated at once, only one notifies.
if (( rc == 1 )) && ( set -C; echo "$reason" > "$flag" ) 2>/dev/null; then
    rroh_log usage_gate "$reason"
    rroh_notify "⏸ usage gate: $reason. Autonomous loops paused until it drops."
elif (( rc == 0 )) && rm "$flag" 2>/dev/null; then
    rroh_log usage_gate "cleared: $reason"
    rroh_notify "▶ usage gate cleared: $reason"
fi
exit "$rc"
