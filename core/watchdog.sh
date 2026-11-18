#!/usr/bin/env bash
# Watchdog: restarts the manager loop when its heartbeat goes stale and the
# bridge when /api/health stops answering. Alerts go through the BACKUP bridge,
# since the primary is the thing that may be down. Exponential backoff between
# restarts so a crash-looping manager doesn't burn the plan's usage.
#
#   bash core/start.sh starts it in tmux (watchdog.tmux_session)
#   bash core/watchdog.sh --once     # single check, for cron or testing
#
# Config: watchdog.* and manager.*_tmux_session in config.yaml.

set -u   # no -e: a monitor must survive transient failures
source "$(dirname "$0")/lib.sh"

HEARTBEAT="$RROH_STATE_DIR/manager_heartbeat"
PRIMARY_URL="$(rroh_bridge_url)"
BACKUP_URL="http://127.0.0.1:${RROH_BACKUP_PORT:-8444}"
MGR_SESSION="${RROH_MANAGER_SESSION:-mgr-manager}"
BRIDGE_SESSION="${RROH_BRIDGE_SESSION:-mgr-bridge}"
INTERVAL="${RROH_WATCHDOG_INTERVAL:-30}"
STALE="${RROH_WATCHDOG_STALE_AFTER:-300}"
BACKOFF_BASE="${RROH_WATCHDOG_BACKOFF_BASE:-30}"
BACKOFF_MAX="${RROH_WATCHDOG_BACKOFF_MAX:-600}"
MAX_RESTARTS="${RROH_WATCHDOG_MAX_RESTARTS:-20}"

log() { rroh_log watchdog "$*"; }
alert() { rroh_notify "[System-Backup] watchdog: $*" "${TELEGRAM_CHAT_ID_BACKUP:-}" "$BACKUP_URL"; }

STARTED_AT=$(date +%s)

heartbeat_age() {
    # no heartbeat yet: count from watchdog start, so a manager that is still
    # booting isn't restarted by a watchdog launched at the same moment
    [ -f "$HEARTBEAT" ] || { echo $(( $(date +%s) - STARTED_AT )); return; }
    echo $(( $(date +%s) - $(stat -c %Y "$HEARTBEAT") ))
}

restart_session() {  # restart_session <tmux-name> <command>
    rroh_tmux_new "$1" "$2"
}

bridge_ok() { curl -sf --max-time 10 "$PRIMARY_URL/api/health" 2>/dev/null | grep -q '"service":"rro-harness-bridge"'; }

mgr_restarts=0; bridge_restarts=0; backoff=$BACKOFF_BASE

check() {
    if ! bridge_ok; then
        bridge_restarts=$((bridge_restarts + 1))
        log "bridge unhealthy (restart #$bridge_restarts)"
        restart_session "$BRIDGE_SESSION" "uv run python -m core.bridge"
        [ "$bridge_restarts" -ge 3 ] && alert "primary bridge failed $bridge_restarts restarts in a row"
        return 1
    fi
    bridge_restarts=0

    local age; age=$(heartbeat_age)
    if [ "$age" -gt "$STALE" ]; then
        if [ "$mgr_restarts" -ge "$MAX_RESTARTS" ]; then
            log "manager stale ${age}s; gave up after $MAX_RESTARTS restarts"
            return 1
        fi
        mgr_restarts=$((mgr_restarts + 1))
        log "heartbeat stale ${age}s > ${STALE}s; restarting manager (#$mgr_restarts, backoff ${backoff}s)"
        alert "manager heartbeat stale ${age}s, restart #$mgr_restarts"
        restart_session "$MGR_SESSION" "uv run python -m core.manager_loop"
        sleep "$backoff"
        backoff=$(( backoff * 2 > BACKOFF_MAX ? BACKOFF_MAX : backoff * 2 ))
        return 1
    fi
    if [ "$mgr_restarts" -gt 0 ]; then
        log "manager healthy again after $mgr_restarts restart(s)"
    fi
    mgr_restarts=0; backoff=$BACKOFF_BASE
    return 0
}

if [ "${1:-}" = "--once" ]; then
    check; exit $?
fi

log "watching heartbeat=$HEARTBEAT bridge=$PRIMARY_URL every ${INTERVAL}s"
while true; do
    check
    sleep "$INTERVAL"
done
