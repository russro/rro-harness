#!/usr/bin/env bash
# tmux_send.sh — type a message into a live interactive agent pane, submit it, verify it landed.
#
#   tmux_send.sh <session> <message | @file> [--clear]
#
# Exit: 0 delivered (verified in the pane), 2 refused (pane not safe to type into),
#       3 sent but not verified. The final pane tail is printed either way; quote it
#       when you report back.
# --clear wipes unsent text in the input box first. Only with the user's OK: it may be theirs.

set -u
RROH_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$RROH_ROOT/core/lib.sh"

die() { echo "tmux_send: $*" >&2; exit "${2:-2}"; }
ps_py() { uv run --quiet --project "$RROH_ROOT" python "$RROH_ROOT/harnesses/tmux_send/pane_state.py" "$@"; }

[ $# -ge 2 ] || die "usage: tmux_send.sh <session> <message | @file> [--clear]"
S="$1"; MSG_ARG="$2"; CLEAR=0
[ "${3:-}" = "--clear" ] && CLEAR=1
T="=$S:"
tmux has-session -t "=$S" 2>/dev/null || die "no tmux session '$S'"
eval "$(ps_py shell-config)"   # SETTLE VERIFY_WAIT RETRIES

capture() { tmux capture-pane -e -p -t "$T"; }
show_tail() { tmux capture-pane -p -t "$T" | grep -v '^\s*$' | tail -n "${1:-8}"; }

# 1. Pane state
state=$(capture | ps_py classify)
case "$state" in
    idle|busy) ;;
    unsent)
        if [ "$CLEAR" = 1 ]; then tmux send-keys -t "$T" C-u; sleep 0.5
        else show_tail; die "input box holds unsent text (maybe the user's). Ask: submit it, discard it (--clear), or send after."; fi ;;
    blocked) show_tail; die "pane shows a prompt/menu/dialog. Report it to the user; don't type." ;;
    *)       show_tail; die "can't find the input box (state=$state). Not typing blind." ;;
esac

# 2. Compose: one line. A raw newline submits early. Kept under state_dir, not /tmp.
mkdir -p "$RROH_STATE_DIR/tmux_send"
MSG_FILE="$RROH_STATE_DIR/tmux_send/$S.txt"
if [[ "$MSG_ARG" == @* ]]; then cat "${MSG_ARG#@}"; else printf '%s' "$MSG_ARG"; fi \
    | tr '\n' ' ' | sed 's/  */ /g; s/ $//' > "$MSG_FILE"
MSG=$(cat "$MSG_FILE")
[ -n "$MSG" ] || die "empty message"

# 3. Send: literal text, pause, then Enter as its own call (a trailing newline in the
#    same send-keys is not always taken as submit).
tmux send-keys -t "$T" -l -- "$MSG"
sleep "$SETTLE"
tmux send-keys -t "$T" Enter
sleep "$VERIFY_WAIT"

# 4. Verify, pressing Enter again at most RETRIES times.
for ((i = 0; i <= RETRIES; i++)); do
    result=$(capture | ps_py verify "$MSG_FILE")
    case "$result" in
        delivered)
            rroh_log tmux_send "delivered to $S: ${MSG:0:80}"
            show_tail 6; exit 0 ;;
        in_box|pasted)
            [ "$i" -lt "$RETRIES" ] && { tmux send-keys -t "$T" Enter; sleep 3; } ;;
        not_seen)
            # box empty but text not in view: queued behind a long turn, or scrolled off
            [ "$i" -lt "$RETRIES" ] && sleep 3 ;;
    esac
done
rroh_log tmux_send "NOT verified for $S (last=$result)"
show_tail 10
echo "tmux_send: not verified (last check: $result). Report the pane state above; don't claim delivery." >&2
exit 3
