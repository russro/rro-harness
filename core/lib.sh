# Shared shell helpers. Source from any script:
#   source "$(git -C "$(dirname "$0")" rev-parse --show-toplevel)/core/lib.sh"
#
# Provides RROH_* config vars (see core/config.py:_SHELL_KEYS), .env values,
# and: rroh_log, rroh_notify, rroh_bridge_url.

RROH_ROOT="${RROH_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

if [ -f "$RROH_ROOT/.env" ]; then
    set -a; source "$RROH_ROOT/.env"; set +a
fi

# One Python call at source time; cheap enough for scripts, not for tight loops.
if [ -z "${RROH_CONFIG_LOADED:-}" ]; then
    eval "$(cd "$RROH_ROOT" && uv run --quiet python -m core.config env)"
    export RROH_CONFIG_LOADED=1
fi

mkdir -p "${RROH_LOG_DIR:-$RROH_ROOT/logs}" "${RROH_STATE_DIR:-$RROH_ROOT/state}"

rroh_bridge_url() {
    echo "${TELEGRAM_BRIDGE_URL:-http://127.0.0.1:${RROH_BRIDGE_PORT:-8443}}"
}

# rroh_log <component> <message...>  → logs/<component>.log + stderr
rroh_log() {
    local comp="$1"; shift
    local line
    line="[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [$comp] $*"
    echo "$line" >> "${RROH_LOG_DIR}/${comp}.log"
    echo "$line" >&2
}

# rroh_notify <message> [chat_id] [bridge_url]  → POST /api/send, never fails the caller
rroh_notify() {
    local msg="$1" chat_id="${2:-}" url="${3:-$(rroh_bridge_url)}"
    local payload
    payload=$(python3 -c 'import json,sys; d={"message":sys.argv[1]}; sys.argv[2] and d.update(chat_id=sys.argv[2]); print(json.dumps(d))' "$msg" "$chat_id")
    curl -sf --connect-timeout 5 --max-time 30 -X POST "$url/api/send" \
        -H 'Content-Type: application/json' -d "$payload" >/dev/null 2>&1 || true
}

# rroh_tmux_new <session> <command>  → (re)start a detached tmux session in the repo root.
# tmux sessions inherit the tmux *server's* environment, not the caller's, so pass
# the overrides that matter explicitly (secrets still come from .env).
rroh_tmux_new() {
    local name="$1" cmd="$2" var
    local -a envs=()
    for var in RROH_CONFIG TELEGRAM_BRIDGE_URL TELEGRAM_TOKEN TELEGRAM_CHAT_ID; do
        [ -n "${!var:-}" ] && envs+=(-e "$var=${!var}")
    done
    tmux kill-session -t "$name" 2>/dev/null
    tmux new-session -d -s "$name" -c "$RROH_ROOT" "${envs[@]}" "$cmd"
}
