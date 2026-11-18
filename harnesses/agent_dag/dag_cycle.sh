#!/usr/bin/env bash
# One DAG tick: launch ready nodes, then alert on stuck / silently failed ones.
# No LLM in the loop. Safe to run from cron; a flock stops overlapping ticks.
#
#   */10 * * * * cd ~/rro-harness && bash harnesses/agent_dag/dag_cycle.sh path/to/dag.yaml
#
# Stop a DAG for good: touch <state_dir>/agent_dag/<name>/STOP
set -u
source "$(cd "$(dirname "$0")/../.." && pwd)/core/lib.sh"

SPEC="${1:?usage: dag_cycle.sh <dag.yaml>}"
DAG_NAME=$(cd "$RROH_ROOT" && uv run --quiet python -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["name"])' "$SPEC") \
    || { rroh_log agent_dag "cannot read $SPEC"; exit 2; }
MDIR="$RROH_STATE_DIR/agent_dag/$DAG_NAME"
mkdir -p "$MDIR"

[ -f "$MDIR/STOP" ] && { rroh_log agent_dag "$DAG_NAME: STOP present, skipping"; exit 0; }

exec 9>"$MDIR/.lock"
flock -n 9 || { rroh_log agent_dag "$DAG_NAME: previous tick still running"; exit 0; }

dag() { (cd "$RROH_ROOT" && uv run --quiet python -m harnesses.agent_dag.dag "$@"); }

dag validate "$SPEC" >/dev/null || { rroh_notify "[agent-dag $DAG_NAME] spec invalid, DAG halted. Run: dag validate $SPEC"; exit 2; }

launched=$(dag scan "$SPEC" --launch); rc=$?
[ -n "$launched" ] && rroh_notify "[agent-dag $DAG_NAME] launched: $launched"
[ $rc -ne 0 ] && rroh_notify "[agent-dag $DAG_NAME] a launch failed, see logs/agent_dag.log"

alerts=$(dag watchdog "$SPEC")
if [ -n "$alerts" ]; then
    # one alert per node per day, not one per tick
    key="$MDIR/.alerted_$(date +%F)_$(echo "$alerts" | md5sum | cut -c1-8)"
    [ -f "$key" ] || { rroh_notify "$alerts"; touch "$key"; }
fi

# all nodes done → notify once and retire
if dag status "$SPEC" | python3 -c 'import json,sys; sys.exit(0 if all(n["done"] for n in json.load(sys.stdin)) else 1)'; then
    rroh_notify "[agent-dag $DAG_NAME] all nodes done. Retiring (STOP written)."
    date -u +%FT%TZ > "$MDIR/STOP"
fi
