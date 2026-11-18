#!/usr/bin/env bash
# deploy_agent.sh — fire-and-forget subagents in tmux, with the operational rules injected.
#
#   deploy_agent.sh deploy <project> <role> <task | @task_file> [--backend B] [--model M] [--dir D]
#   deploy_agent.sh continue <session> <prompt | @prompt_file> [--force]
#   deploy_agent.sh status [session]
#
# deploy:   new tmux session <prefix>-<project>-<role>-<n>, TASK_BRIEFING.md rendered from
#           briefing_template.md, backend launched with a short pointer prompt, EXIT-trap ping.
# continue: runs the backend's `continue` command in the same tmux session (shell must be idle).
# status:   running / idle / gone per session, plus the last exit code.
#
# State per session: $RROH_STATE_DIR/sessions/<name>/
#   task.md  TASK_BRIEFING.md  run.sh  meta.env  output.log  exit_code  continue_*.{md,sh}

set -u
RROH_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$RROH_ROOT/core/lib.sh"

SESSIONS_DIR="$RROH_STATE_DIR/sessions"
mkdir -p "$SESSIONS_DIR"

die() { echo "deploy_agent: $*" >&2; exit "${2:-1}"; }
py() { (cd "$RROH_ROOT" && uv run --quiet python -m harnesses.deploy_agent.deploy_lib "$@"); }
sanitize() { echo "$1" | tr -c 'A-Za-z0-9_-' '-' | sed 's/-*$//'; }
# "@path" reads the file, anything else is literal text
read_arg() { if [[ "$1" == @* ]]; then cat "${1#@}"; else printf '%s\n' "$1"; fi; }

# A tmux session that still exists is not proof the agent runs: after the agent exits,
# the shell stays. Live = the pane's shell has a child process.
pane_state() {  # → running | idle | gone
    local s="$1" pid
    tmux has-session -t "=$s" 2>/dev/null || { echo gone; return; }
    pid=$(tmux list-panes -t "=$s:" -F '#{pane_pid}' 2>/dev/null | head -1)
    if [ -n "$pid" ] && pgrep -P "$pid" >/dev/null 2>&1; then echo running; else echo idle; fi
}

# write_run_script <out.sh> <session_dir> <label> <command...>
# The EXIT trap is the exit notifier: it fires on normal exit, crash, and SIGHUP/SIGTERM
# (tmux kill-session), and reports exit code, duration and the output tail. Signals get
# their own traps that set 128+n: under SIGHUP `$?` in the EXIT trap can be 0, which
# reported a killed agent as ✅.
write_run_script() {
    local out="$1" sdir="$2" label="$3" cmd="$4"
    local tail_n="${RROH_DEPLOY_EXIT_TAIL:-15}" start_ping=0 name prefix
    name=$(basename "$sdir")
    case "${RROH_DEPLOY_NOTIFY_START:-True}" in True|true|1|yes) start_ping=1 ;; esac
    # launch_prefix: "" = RAM cap via harnesses/mem_guard if installed, "none" = run bare,
    # anything else is used verbatim (e.g. a systemd-run scope).
    prefix="${RROH_DEPLOY_LAUNCH_PREFIX:-}"
    if [ "$prefix" = none ]; then prefix=""
    elif [ -z "$prefix" ] && [ -x "$RROH_ROOT/harnesses/mem_guard/mem_guard.sh" ]; then
        prefix="$(printf %q "$RROH_ROOT/harnesses/mem_guard/mem_guard.sh") run --name $name --"
    fi
    {
        echo '#!/usr/bin/env bash'
        echo 'set -u'
        printf 'source %q\n' "$RROH_ROOT/core/lib.sh"
        printf 'SDIR=%q; LABEL=%q; TAIL_N=%q\n' "$sdir" "$label" "$tail_n"
        # gpu_lease and other per-agent tools identify the holder by this name.
        printf 'export RROH_AGENT_NAME=%q\n' "$name"
        cat <<'EOF'
START=$(date +%s)
_SIG_RC=""
_on_exit() {
    local rc=$? dur icon tail
    [ -n "$_SIG_RC" ] && rc=$_SIG_RC
    dur=$(( $(date +%s) - START ))
    echo "$rc" > "$SDIR/exit_code"
    sleep 1   # let pipe-pane flush
    tail=$(tail -n "$TAIL_N" "$SDIR/output.log" 2>/dev/null | sed 's/\x1b\[[0-9;?]*[A-Za-z]//g' | cut -c1-300)
    if [ "$rc" -eq 0 ]; then icon="✅"; else icon="❌"; fi
    rroh_notify "$icon $LABEL agent exited $rc ($((dur/60))m $((dur%60))s). Changelog in the project's changelogs/.
$( [ "$rc" -ne 0 ] && printf 'Last lines:\n%s' "$tail" )"
}
trap '_SIG_RC=129; exit 129' HUP
trap '_SIG_RC=130; exit 130' INT
trap '_SIG_RC=143; exit 143' TERM
trap _on_exit EXIT
EOF
        [ "$start_ping" = 1 ] && echo 'rroh_notify "🚀 $LABEL started (tmux '"$name"')"'
        echo "$prefix $cmd"
    } > "$out"
    chmod +x "$out"
}

cmd_deploy() {
    local project role task backend="${RROH_DEFAULT_BACKEND:-claude}" model="${RROH_DEFAULT_MODEL:-opus}" dir=""
    [ $# -ge 3 ] || die "usage: deploy <project> <role> <task | @file> [--backend B] [--model M] [--dir D]" 2
    project=$(sanitize "$1"); role=$(sanitize "$2"); task=$(read_arg "$3"); shift 3
    while [ $# -gt 0 ]; do
        case "$1" in
            --backend) backend="$2"; shift 2 ;;
            --model)   model="$2"; shift 2 ;;
            --dir)     dir="$2"; shift 2 ;;
            *) die "unknown option $1" 2 ;;
        esac
    done
    dir="${dir:-$RROH_PROJECTS_ROOT/$project}"
    [ -d "$dir" ] || die "project directory does not exist: $dir"
    dir="$(cd "$dir" && pwd)"

    local name sdir prompt cmd label
    name=$(py next-name "$project" "$role") || die "could not pick a session name"
    sdir="$SESSIONS_DIR/$name"
    mkdir -p "$sdir"
    printf '%s\n' "$task" > "$sdir/task.md"
    py briefing --session "$name" --project "$project" --role "$role" --backend "$backend" \
        --model "$model" --project-dir "$dir" --task-file "$sdir/task.md" \
        --out "$sdir/TASK_BRIEFING.md" >/dev/null || die "briefing render failed"
    prompt=$(py pointer "$sdir/TASK_BRIEFING.md")
    cmd=$(py cmd "$backend" first "$model" "$prompt" "$dir") || die "backend '$backend' not configured"
    label="[$role — $project]"

    write_run_script "$sdir/run.sh" "$sdir" "$label" "$cmd"
    {
        printf 'PROJECT=%q\nROLE=%q\nBACKEND=%q\nMODEL=%q\nPROJECT_DIR=%q\n' \
            "$project" "$role" "$backend" "$model" "$dir"
        printf 'DEPLOYED_AT=%q\n' "$(date -u +%FT%TZ)"
    } > "$sdir/meta.env"

    tmux new-session -d -s "$name" -c "$dir" || die "tmux new-session failed"
    tmux pipe-pane -t "=$name:" -o "cat >> $(printf %q "$sdir/output.log")"
    # Fresh shell, nothing typed yet: send-keys is safe here (unlike a live agent pane,
    # see harnesses/tmux_send).
    tmux send-keys -t "=$name:" "bash $(printf %q "$sdir/run.sh")" Enter

    rroh_log deploy_agent "deployed $name backend=$backend model=$model dir=$dir"
    echo "$name"
}

cmd_continue() {
    local name prompt force=0
    [ $# -ge 2 ] || die "usage: continue <session> <prompt | @file> [--force]" 2
    name="$1"; prompt=$(read_arg "$2"); shift 2
    [ "${1:-}" = "--force" ] && force=1
    local sdir="$SESSIONS_DIR/$name"
    [ -f "$sdir/meta.env" ] || die "no state for $name in $SESSIONS_DIR"
    # shellcheck disable=SC1091
    source "$sdir/meta.env"

    case "$(pane_state "$name")" in
        gone)    die "tmux session $name is gone; deploy a new one" 3 ;;
        running) [ "$force" = 1 ] || die "$name is still running; retry when idle or pass --force" 3 ;;
    esac

    local ts pfile cmd
    ts=$(date -u +%Y%m%dT%H%M%SZ)
    pfile="$sdir/continue_$ts.md"
    printf '%s\n' "$prompt" > "$pfile"
    # NOTE: generic `continue` resumes the most recent conversation in PROJECT_DIR. With two
    # agents in one directory it can pick the wrong one; see README "Failure modes".
    cmd=$(py cmd "$BACKEND" continue "$MODEL" \
        "Follow-up instructions are in $pfile. Read and carry them out; same rules as your briefing." \
        "$PROJECT_DIR") || die "backend '$BACKEND' has no continue command"
    write_run_script "$sdir/continue_$ts.sh" "$sdir" "[$ROLE — $PROJECT]" "$cmd"
    tmux send-keys -t "=$name:" "bash $(printf %q "$sdir/continue_$ts.sh")" Enter
    rroh_log deploy_agent "continued $name ($pfile)"
    echo "$name"
}

cmd_status() {
    local names s rc
    if [ $# -ge 1 ]; then names="$1"
    else names=$(ls "$SESSIONS_DIR" 2>/dev/null | grep "^${RROH_SESSION_PREFIX:-agt}-" || true); fi
    for s in $names; do
        rc=$(cat "$SESSIONS_DIR/$s/exit_code" 2>/dev/null || echo -)
        printf '%-40s %-8s last_exit=%s\n' "$s" "$(pane_state "$s")" "$rc"
    done
}

# sourced (tests): define the functions only
[[ "${BASH_SOURCE[0]}" == "$0" ]] || return 0

case "${1:-}" in
    deploy)   shift; cmd_deploy "$@" ;;
    continue) shift; cmd_continue "$@" ;;
    status)   shift; cmd_status "$@" ;;
    *) sed -n '2,15p' "$0" >&2; exit 2 ;;
esac
