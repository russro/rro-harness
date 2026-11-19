# Shared shell helpers. Source from any script:
#   source "$(git -C "$(dirname "$0")" rev-parse --show-toplevel)/core/lib.sh"
#
# Provides RROH_* config vars (see core/config.py:_SHELL_KEYS), .env values,
# and: rroh_log, rroh_notify, rroh_bridge_url, rroh_bridge_curl, rroh_tmux_new.
# .env wins over the caller's environment (same rule as core/config.py:load_dotenv).

# Runtime files (chat DB, prompts, logs) must not be readable by other local users.
umask 077

RROH_ROOT="${RROH_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
RROH_ENV_FILE="${RROH_ENV_FILE:-$RROH_ROOT/.env}"

if [ -f "$RROH_ENV_FILE" ]; then
    set -a; source "$RROH_ENV_FILE"; set +a
fi

# One Python call at source time; cheap enough for scripts, not for tight loops.
if [ -z "${RROH_CONFIG_LOADED:-}" ]; then
    eval "$(cd "$RROH_ROOT" && uv run --quiet python -m core.config env)"
    export RROH_CONFIG_LOADED=1
fi

mkdir -p -m 700 "${RROH_LOG_DIR:-$RROH_ROOT/logs}" "${RROH_STATE_DIR:-$RROH_ROOT/state}"
chmod 700 "${RROH_LOG_DIR:-$RROH_ROOT/logs}" "${RROH_STATE_DIR:-$RROH_ROOT/state}" 2>/dev/null || true

# Same derivation as core/config.py:bridge_url (bridge.port; $TELEGRAM_BRIDGE_URL overrides)
rroh_bridge_url() {
    echo "${TELEGRAM_BRIDGE_URL:-http://127.0.0.1:${RROH_BRIDGE_PORT:-8443}}"
}

# rroh_bridge_curl <curl args...>  → curl with the bridge bearer token. The header goes
# through a here-string (-H @-) so the token never shows up in `ps`.
rroh_bridge_curl() {
    curl -H @- "$@" <<< "Authorization: Bearer ${BRIDGE_TOKEN:-}"
}

# rroh_log <component> <message...>  → logs/<component>.log + stderr
rroh_log() {
    local comp="$1"; shift
    local line
    line="[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [$comp] $*"
    echo "$line" >> "${RROH_LOG_DIR}/${comp}.log"
    echo "$line" >&2
}

# rroh_send <message> [chat_id] [bridge_url] [wake]  → POST /api/send; 0 only if Telegram took it
rroh_send() {
    local msg="$1" chat_id="${2:-}" url="${3:-$(rroh_bridge_url)}" wake="${4:-}"
    local payload
    payload=$(python3 -c 'import json,sys; d={"message":sys.argv[1]}; sys.argv[2] and d.update(chat_id=sys.argv[2]); sys.argv[3] and d.update(wake=True); print(json.dumps(d))' "$msg" "$chat_id" "$wake")
    # the bridge answers 200 {"success":false} when Telegram rejects the send
    rroh_bridge_curl -sf --connect-timeout 5 --max-time 30 -X POST "$url/api/send" \
        -H 'Content-Type: application/json' -d "$payload" 2>/dev/null | grep -q '"success":true'
}

# rroh_notify <message> [chat_id] [bridge_url]  → like rroh_send, never fails the caller
rroh_notify() {
    rroh_send "$@" || true
}

# rroh_tmux_new <session> <command>  → (re)start a detached tmux session in the repo root.
# tmux sessions inherit the tmux *server's* environment, not the caller's, so pass
# the non-secret overrides that matter explicitly. Never secrets: `-e K=V` is visible
# to every local user in `ps`; Python and lib.sh read .env themselves.
rroh_tmux_new() {
    local name="$1" cmd="$2" var
    local -a envs=()
    for var in RROH_CONFIG RROH_ENV_FILE TELEGRAM_BRIDGE_URL; do
        [ -n "${!var:-}" ] && envs+=(-e "$var=${!var}")
    done
    rroh_tmux_kill "$name"
    tmux new-session -d -s "$name" -c "$RROH_ROOT" "${envs[@]}" "$cmd"
}

# rroh_tmux_kill <session>  → exact-name kill. Plain `-t name` prefix-matches, so
# restarting "X" could kill "X-backup".
rroh_tmux_kill() {
    tmux kill-session -t "=$1" 2>/dev/null
}
