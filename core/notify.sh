#!/usr/bin/env bash
# Send a Telegram message through the bridge (with the bearer token from .env).
# For agents and scripts without the MCP tools:
#
#   bash core/notify.sh "[dev — my-project] done"            personal chat
#   bash core/notify.sh "message" <chat_id>                    another allowed chat
#
# Exit 0 on success, non-zero if the bridge refused or was unreachable.
set -u
source "$(dirname "$0")/lib.sh"
[ $# -ge 1 ] || { echo "usage: notify.sh <message> [chat_id]" >&2; exit 2; }
rroh_send "$1" "${2:-}" || { echo "notify: bridge at $(rroh_bridge_url) refused or unreachable" >&2; exit 1; }
