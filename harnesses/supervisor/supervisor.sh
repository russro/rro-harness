#!/usr/bin/env bash
# supervisor.sh <name> — one tick of a cron-driven autonomous loop.
#
#   lock → DONE check → usage gate → prompt (goals + state + last tick) → backend with a
#   hard timeout → record last tick → ping on failure/timeout.
#
# Loop config: config.yaml supervisor.loops.<name> (+ supervisor.defaults).
# Crontab (uv must be on PATH; cron's default PATH is minimal):
#   PATH=<your-home>/.local/bin:/usr/local/bin:/usr/bin:/bin   (crontab does not expand $HOME)
#   */30 * * * * cd ~/projects/rro-harness && bash harnesses/supervisor/supervisor.sh example >> logs/supervisor_cron.log 2>&1
#
# No `set -e`: in a cron loop a non-zero status is often a valid state, and -e turns it
# into a silent exit.

set -u
RROH_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$RROH_ROOT/core/lib.sh"

NAME="${1:?usage: supervisor.sh <name>}"
COMP="supervisor_$NAME"
log() { rroh_log "$COMP" "$*"; }
supe() { uv run --quiet --project "$RROH_ROOT" python "$RROH_ROOT/harnesses/supervisor/supe.py" "$@"; }

ENV=$(supe env "$NAME") || { log "no config for loop '$NAME'"; exit 1; }
eval "$ENV"   # LOOP_DIR WORKDIR STATE_FILE BACKEND MODEL TIMEOUT_MIN USE_USAGE_GATE NOTIFY_OK REMOVE_CRON IS_DONE
mkdir -p "$LOOP_DIR"

# 1. One tick at a time. flock is released by the kernel when this process dies, so a
#    crash never leaves a stale lock (pgrep/tmux checks did: see README).
exec 9>"$LOOP_DIR/lock"
flock -n 9 || { log "previous tick still running, skip"; exit 0; }

# 2. Stop condition, written by the tick itself.
if [ "$IS_DONE" = 1 ]; then
    if [ "$REMOVE_CRON" = 1 ] && crontab -l 2>/dev/null | grep -qE "supervisor\.sh $NAME( |$)"; then
        crontab -l 2>/dev/null | grep -vE "supervisor\.sh $NAME( |$)" | crontab -
        log "state file says DONE; cron line removed"
        rroh_notify "🏁 [$NAME supervisor] DONE. Cron removed. State: $STATE_FILE"
    else
        log "state file says DONE; skipping"
    fi
    exit 0
fi

# 3. Plan-usage gate (harnesses/usage_gate: exit 0 = run, 1 = paused). It notifies on flips itself.
GATE="$RROH_ROOT/harnesses/usage_gate/usage_gate.sh"
if [ "$USE_USAGE_GATE" = 1 ] && [ -x "$GATE" ]; then
    reason=$("$GATE") || { log "paused by usage gate: $reason"; exit 0; }
fi

# 4. Prompt: written to a file, the backend gets a short pointer.
TICK=$(supe next-tick "$NAME")
PROMPT_FILE=$(supe prompt "$NAME") || { log "prompt build failed"; exit 1; }
POINTER="Read $PROMPT_FILE and run one tick of the $NAME supervisor exactly as it describes."
CMD=$(cd "$RROH_ROOT" && uv run --quiet python -m harnesses.deploy_agent.deploy_lib \
      cmd "$BACKEND" first "$MODEL" "$POINTER" "$WORKDIR") || { log "backend '$BACKEND' not configured"; exit 1; }

# 5. Run with a hard cap. A changed prompt file only reaches the NEXT tick, so the cap is
#    also the longest a correction can take to land.
TICK_LOG="$LOOP_DIR/tick_$(printf %05d "$TICK").log"
export RROH_AGENT_NAME="supe-$NAME"   # holder name for gpu_lease etc.
log "tick $TICK start ($BACKEND:$MODEL, cap ${TIMEOUT_MIN}m)"
START=$(date +%s)
# 9>&- : don't hand the lock fd to the agent. A tmux server or worker it starts would
# inherit it and hold the lock long after this tick ends.
(cd "$WORKDIR" && eval "timeout ${TIMEOUT_MIN}m $CMD") > "$TICK_LOG" 2>&1 9>&-
RC=$?
DUR=$(( $(date +%s) - START ))
supe record "$NAME" "$RC" "$DUR" "$TICK_LOG" >/dev/null
log "tick $TICK end rc=$RC ${DUR}s"

# 6. Ping. Success stays quiet by default: the tick sends its own 1-3 line report.
if [ "$RC" -eq 124 ]; then
    rroh_notify "⚠️ [$NAME supervisor] tick $TICK timed out at ${TIMEOUT_MIN} min. Log: $TICK_LOG"
elif [ "$RC" -ne 0 ]; then
    rroh_notify "❌ [$NAME supervisor] tick $TICK exited $RC after $((DUR/60))m.
$(tail -n 5 "$TICK_LOG" | cut -c1-200)"
elif [ "$NOTIFY_OK" = 1 ]; then
    rroh_notify "✅ [$NAME supervisor] tick $TICK ok ($((DUR/60))m)"
fi

# Keep the last 50 tick logs.
ls -1t "$LOOP_DIR"/tick_*.log 2>/dev/null | tail -n +51 | xargs -r rm -f
exit 0
