#!/usr/bin/env bash
# Push protocol, the mechanical half. The manager does the judgement half (docs, commit
# messages) first; see README.md "Prompt snippets".
#
#   bash harnesses/standup_push/push.sh [--auto-commit] [--no-backup] [--dry-run] [repo ...]
#
# 1. tmux clean    kill agent sessions (deploy prefix) whose agent process has exited
# 2. hygiene       repos that track agent artifacts are NOT committed or pushed
# 3. index         run push.index_cmd if set (e.g. rebuild a learnings index)
# 4. commits       --auto-commit only: one commit per top-level dir, secrets/logs excluded
# 5. push          `timeout N git push` per repo that is ahead of its upstream
# 6. backup        restic_backup.sh (snapshot + shrink guard)
# Ends with a one-message summary to Telegram.
set -u
source "$(cd "$(dirname "$0")/../.." && pwd)/core/lib.sh"
HERE="$(cd "$(dirname "$0")" && pwd)"

AUTO=0; BACKUP=1; DRY=0; REPOS=()
for a in "$@"; do
    case "$a" in
        --auto-commit) AUTO=1 ;;
        --no-backup)   BACKUP=0 ;;
        --dry-run)     DRY=1 ;;
        *)             REPOS+=("$(cd "$a" && pwd)") ;;
    esac
done

cfg() { (cd "$RROH_ROOT" && uv run --quiet python -m core.config get "$1" 2>/dev/null); }
PUSH_TIMEOUT=$(cfg push.push_timeout_s || echo 30)
INDEX_CMD=$(cfg push.index_cmd || true)
GRACE=$(cfg push.tmux_grace_s || echo 180)
EXCLUDE=$(cfg push.commit_exclude || echo '(^|/)\.env|credentials|\.(key|pem|p12|log)$|__pycache__|\.pyc$|node_modules|(^|/)logs/')
if [ ${#REPOS[@]} -eq 0 ]; then
    mapfile -t REPOS < <(cfg push.repos | sed -n 's/^- //p')
    [ ${#REPOS[@]} -eq 0 ] && for d in "$RROH_PROJECTS_ROOT"/*/; do [ -d "$d/.git" ] && REPOS+=("${d%/}"); done
    for i in "${!REPOS[@]}"; do REPOS[$i]="${REPOS[$i]/#\~/$HOME}"; done
fi
run() { if [ $DRY -eq 1 ]; then echo "DRY: $*"; else "$@"; fi; }
SUMMARY=()

# 1. tmux clean ---------------------------------------------------------------
killed=0; now=$(date +%s)
for s in $(tmux ls -F '#{session_name}' 2>/dev/null | grep "^${RROH_SESSION_PREFIX}-" || true); do
    created=$(tmux display-message -p -t "$s" '#{session_created}' 2>/dev/null || echo "$now")
    [ $((now - created)) -lt "$GRACE" ] && continue
    read -r pid cmd < <(tmux list-panes -t "$s" -F '#{pane_pid} #{pane_current_command}' | head -1)
    case "$cmd" in bash|sh|zsh|fish) ;; *) continue ;; esac
    pgrep -P "$pid" >/dev/null 2>&1 && continue
    run tmux kill-session -t "=$s" && killed=$((killed + 1))
done
SUMMARY+=("tmux: $killed dead sessions killed")

# 2-5. per repo ---------------------------------------------------------------
[ -n "$INDEX_CMD" ] && { (cd "$RROH_ROOT" && run bash -c "$INDEX_CMD") || SUMMARY+=("⚠️ index_cmd failed"); }

for repo in "${REPOS[@]}"; do
    name=$(basename "$repo")
    [ -d "$repo/.git" ] || { SUMMARY+=("⚠️ $name: not a git repo"); continue; }

    if ! hy=$(cd "$RROH_ROOT" && uv run --quiet python -m harnesses.repo_hygiene.hygiene "$repo" 2>/dev/null); then
        SUMMARY+=("❌ $name: tracked agent artifacts, skipped ($(echo "$hy" | head -1))")
        continue
    fi

    if [ $AUTO -eq 1 ]; then
        mapfile -t files < <(git -C "$repo" status --porcelain=v1 --untracked-files=all \
            | cut -c4- | sed 's/.* -> //' | grep -vE "$EXCLUDE")
        n_commits=0
        for dir in $(printf '%s\n' "${files[@]}" | grep . | cut -d/ -f1 | sort -u); do
            group=(); for f in "${files[@]}"; do [ "${f%%/*}" = "$dir" ] && group+=("$f"); done
            run git -C "$repo" add -A -- "${group[@]}" || continue
            run git -C "$repo" commit -q -m "chore: update $dir (${#group[@]} files)" -- "${group[@]}" \
                && n_commits=$((n_commits + 1))
        done
        [ $n_commits -gt 0 ] && SUMMARY+=("$name: $n_commits auto commits")
    fi

    if ! git -C "$repo" rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then
        SUMMARY+=("⚠️ $name: no upstream, not pushed"); continue
    fi
    ahead=$(git -C "$repo" rev-list --count '@{u}..HEAD' 2>/dev/null || echo 0)
    dirty=$(git -C "$repo" status --porcelain | wc -l)
    if [ "$ahead" -gt 0 ]; then
        # never a bare `git push` from an agent: a credential helper waiting for a TTY hangs forever
        if run timeout "$PUSH_TIMEOUT" git -C "$repo" push -q; then
            extra=""; [ "$dirty" -gt 0 ] && extra=", $dirty uncommitted"
            SUMMARY+=("✅ $name: pushed $ahead$extra")
        else
            SUMMARY+=("❌ $name: push failed/timed out (${PUSH_TIMEOUT}s)")
        fi
    elif [ "$dirty" -gt 0 ]; then
        SUMMARY+=("$name: up to date, $dirty uncommitted")
    fi
done

# 6. backup -------------------------------------------------------------------
if [ $BACKUP -eq 1 ]; then
    if run bash "$HERE/restic_backup.sh"; then SUMMARY+=("backup: ok"); else SUMMARY+=("❌ backup failed, see logs/restic_*.log"); fi
fi

body=$(printf '%s\n' "${SUMMARY[@]}")
rroh_log push "$body"
msg="[push] $body"
[ $DRY -eq 1 ] && echo "$msg" || rroh_notify "$msg"
