#!/usr/bin/env bash
# Start (or restart) the whole stack in tmux.
#
#   bash core/start.sh            bridge + manager loop + watchdog
#   bash core/start.sh --backup   also the backup bridge + backup loop
#   bash core/start.sh --stop     kill every session this script starts
#
# Session names come from config.yaml (manager.*_tmux_session).

set -u
source "$(dirname "$0")/lib.sh"
cd "$RROH_ROOT"

BRIDGE="${RROH_BRIDGE_SESSION:-mgr-bridge}"
MANAGER="${RROH_MANAGER_SESSION:-mgr-manager}"
BACKUP_MANAGER="${RROH_BACKUP_MANAGER_SESSION:-mgr-manager-backup}"
SESSIONS=("$BRIDGE" "$MANAGER" "${BRIDGE}-backup" "$BACKUP_MANAGER" "mgr-watchdog")

start() {  # start <name> <command>
    tmux kill-session -t "$1" 2>/dev/null
    tmux new-session -d -s "$1" -c "$RROH_ROOT" "$2"
    echo "started $1"
}

case "${1:-}" in
    --stop)
        for s in "${SESSIONS[@]}"; do tmux kill-session -t "$s" 2>/dev/null && echo "stopped $s"; done
        exit 0 ;;
esac

start "$BRIDGE" "uv run python -m core.bridge"
for _ in $(seq 1 20); do
    curl -sf --max-time 2 "$(rroh_bridge_url)/api/health" >/dev/null && break
    sleep 1
done
curl -sf --max-time 2 "$(rroh_bridge_url)/api/health" >/dev/null \
    || { echo "bridge did not come up; see logs/bridge.log"; exit 1; }
start "$MANAGER" "uv run python -m core.manager_loop"

if [ "${1:-}" = "--backup" ]; then
    start "${BRIDGE}-backup" "uv run python -m core.bridge --backup"
    start "$BACKUP_MANAGER" "uv run python -m core.manager_loop --backup"
fi

start "mgr-watchdog" "bash core/watchdog.sh"
