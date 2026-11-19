#!/usr/bin/env bash
# Start (or restart) the whole stack in tmux.
#
#   bash core/start.sh            bridge + manager loop + watchdog
#   bash core/start.sh --backup   also the backup bridge + backup loop
#   bash core/start.sh --stop     kill every session this script starts
#
# Session names come from config.yaml (manager.*_tmux_session).

set -u
umask 077  # chat DB, prompts and logs are owner-only (lib.sh sets it too)
# Generate the bridge API token on first run (before lib.sh sources .env).
(cd "$(dirname "$0")/.." && uv run --quiet python -m core.config ensure-token)
source "$(dirname "$0")/lib.sh"
cd "$RROH_ROOT"

BRIDGE="${RROH_BRIDGE_SESSION:-mgr-bridge}"
MANAGER="${RROH_MANAGER_SESSION:-mgr-manager}"
BACKUP_MANAGER="${RROH_BACKUP_MANAGER_SESSION:-mgr-manager-backup}"
WATCHDOG="${RROH_WATCHDOG_SESSION:-mgr-watchdog}"
SESSIONS=("$BRIDGE" "$MANAGER" "${BRIDGE}-backup" "$BACKUP_MANAGER" "$WATCHDOG")

start() {  # start <name> <command>
    rroh_tmux_new "$1" "$2"
    echo "started $1"
}

case "${1:-}" in
    --stop)
        for s in "${SESSIONS[@]}"; do rroh_tmux_kill "$s" && echo "stopped $s"; done
        exit 0 ;;
esac

# our bridge, not whatever else answers on the port
bridge_up() { curl -sf --max-time 2 "$(rroh_bridge_url)/api/health" 2>/dev/null | grep -q '"service":"rro-harness-bridge"'; }

start "$BRIDGE" "uv run python -m core.bridge"
for _ in $(seq 1 20); do
    bridge_up && break
    sleep 1
done
bridge_up || { echo "bridge did not come up on $(rroh_bridge_url) (port in use by something else?); see logs/bridge.log"; exit 1; }
start "$MANAGER" "uv run python -m core.manager_loop"

if [ "${1:-}" = "--backup" ]; then
    start "${BRIDGE}-backup" "uv run python -m core.bridge --backup"
    start "$BACKUP_MANAGER" "uv run python -m core.manager_loop --backup"
fi

start "$WATCHDOG" "bash core/watchdog.sh"
