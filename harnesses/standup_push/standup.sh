#!/usr/bin/env bash
# Daily standup: assemble the facts (no LLM), then wake the manager to post the report.
#
#   0 8 * * 1-5 cd ~/rro-harness && bash harnesses/standup_push/standup.sh >> logs/standup_cron.log 2>&1
#   bash harnesses/standup_push/standup.sh --direct    # skip the manager, post the raw facts
#
# The wake message goes through POST /api/send with "wake": true, so the bridge stores it
# as an unaddressed row and the manager loop picks it up like a user message.
set -u
source "$(cd "$(dirname "$0")/../.." && pwd)/core/lib.sh"

FILE=$(cd "$RROH_ROOT" && uv run --quiet python -m harnesses.standup_push.standup) \
    || { rroh_notify "[standup] assembling the standup failed, see logs/standup.log"; exit 1; }
CHAT=$(cd "$RROH_ROOT" && uv run --quiet python -m core.config get standup.chat_id 2>/dev/null || true)

if [ "${1:-}" = "--direct" ]; then
    rroh_notify "$(head -c 3800 "$FILE")" "$CHAT"
    exit 0
fi

MSG="[standup] Daily standup input is ready: $FILE
Read it and post the standup report${CHAT:+ to chat $CHAT}. Format: what moved (per repo, one line),
agents running and anything stuck (>24h or no progress), FAIL/DIRTY repo lines verbatim,
top TODO items, ideas touched, the disk line verbatim (flag ⚠️). Then 'Needs you:' with
decisions only the user can make. Under 15 lines. Do not fix anything during standup."

payload=$(python3 -c 'import json,sys; print(json.dumps({"message": sys.argv[1], "wake": True}))' "$MSG")
curl -sf --connect-timeout 5 --max-time 30 -X POST "$(rroh_bridge_url)/api/send" \
    -H 'Content-Type: application/json' -d "$payload" >/dev/null \
    || { rroh_log standup "bridge unreachable; standup not posted ($FILE)"; exit 1; }
rroh_log standup "manager woken with $FILE"
