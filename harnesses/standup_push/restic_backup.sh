#!/usr/bin/env bash
# Nightly restic snapshot with a deletion/shrink guard.
#
#   30 2 * * * cd ~/rro-harness && bash harnesses/standup_push/restic_backup.sh >> logs/restic_cron.log 2>&1
#   bash harnesses/standup_push/restic_backup.sh --dry-run
#
# Snapshots, not sync: deleting or truncating a local file cannot remove the good copy
# from earlier snapshots (a mirror-style sync copies the damage over the backup).
#
#   1. backup_guard.py diffs a file manifest against last run. On mass deletion /
#      truncation it alerts and tags the snapshot `guard-alert`; the backup still runs.
#   2. forget/prune never run on a guard-alert night (would age out the good snapshots).
#      Prune (repack) on Sundays only.
#   3. restic check weekly; with a 2% data read on the 1st of the month.
#   4. Any failure, stale latest snapshot, or guard alert → Telegram.
#
# Credentials come from .env: RESTIC_PASSWORD (or RESTIC_PASSWORD_FILE) plus your
# backend's keys (B2_ACCOUNT_ID/B2_ACCOUNT_KEY, AWS_*, ...). Repo + paths from config.
set -u
source "$(cd "$(dirname "$0")/../.." && pwd)/core/lib.sh"

cfg() { (cd "$RROH_ROOT" && uv run --quiet python -m core.config get "$1"); }
say() { rroh_log restic "$1"; rroh_notify "[backup] $1"; }

RESTIC="$(command -v restic || true)"
[ -n "$RESTIC" ] || { say "FAILED: restic not installed"; exit 1; }
export RESTIC_REPOSITORY="${RESTIC_REPOSITORY:-$(cfg backup_restic.repository)}"
[ -n "${RESTIC_PASSWORD:-}${RESTIC_PASSWORD_FILE:-}" ] || { say "FAILED: RESTIC_PASSWORD not set in .env"; exit 1; }
mapfile -t ROOTS < <(cd "$RROH_ROOT" && uv run --quiet python -c \
    'from core import config; [print(config.resolve_path(p)) for p in config.get("backup_restic.paths", [])]')
[ "${#ROOTS[@]}" -gt 0 ] || { say "FAILED: backup_restic.paths is empty"; exit 1; }
EXCLUDES=$(cd "$RROH_ROOT" && uv run --quiet python -c \
    'from core import config; p=config.get("backup_restic.excludes_file"); print(config.resolve_path(p) if p else "")')
TAG="$(cfg backup_restic.tag || echo rroh-backup)"
KEEP_D="$(cfg backup_restic.keep_daily || echo 14)"
KEEP_W="$(cfg backup_restic.keep_weekly || echo 8)"
KEEP_M="$(cfg backup_restic.keep_monthly || echo 12)"
STALE_H="$(cfg backup_restic.stale_after_h || echo 36)"

exec 9>"$RROH_STATE_DIR/restic_backup.lock"
flock -n 9 || { rroh_log restic "another backup is running"; exit 0; }

DRY=""; [ "${1:-}" = "--dry-run" ] && DRY="--dry-run"
LOG="$RROH_LOG_DIR/restic_$(date +%Y%m%d).log"
rroh_log restic "start ${DRY:+(dry run) }→ $RESTIC_REPOSITORY: ${ROOTS[*]}"

# stale-snapshot check, before tonight's run
last=$("$RESTIC" snapshots --no-lock --json --latest 1 --tag "$TAG" 2>/dev/null \
    | python3 -c 'import sys,json; s=json.load(sys.stdin); print(s[-1]["time"] if s else "")' 2>/dev/null)
if [ -n "$last" ]; then
    age_h=$(( ($(date +%s) - $(date -d "$last" +%s 2>/dev/null || date +%s)) / 3600 ))
    [ "$age_h" -gt "$STALE_H" ] && say "WARNING: latest snapshot is ${age_h}h old ($last)"
fi

# 1. guard
# a dry run compares but doesn't save a manifest: rehearsals must not move the baseline
guard_json=$(cd "$RROH_ROOT" && uv run --quiet python -m harnesses.standup_push.backup_guard ${DRY:+--no-save} "${ROOTS[@]}" 2>>"$LOG")
guard_rc=$?
rroh_log restic "guard: $guard_json"
TAGS=(--tag "$TAG")
if [ $guard_rc -eq 3 ]; then
    TAGS+=(--tag guard-alert)
    say "GUARD ALERT: possible mass deletion/truncation since last run: $guard_json. Earlier snapshots still hold the old data. Retention skipped tonight. Restore: restic restore <snapshot> --target <dir> --include <path>"
fi

# 2. consistent copies of the databases (databases.py); a failed copy is reported, the backup still runs
if [ -z "$DRY" ]; then
    copies=$(cd "$RROH_ROOT" && uv run --quiet python -m harnesses.standup_push.databases copy 2>>"$LOG") \
        || say "WARNING: a database could not be copied: $copies"
    rroh_log restic "databases: $copies"
    [ -d "$RROH_STATE_DIR/db_copies" ] && ROOTS+=("$RROH_STATE_DIR/db_copies")
fi

# 3. backup
EXCL=(); [ -n "$EXCLUDES" ] && [ -f "$EXCLUDES" ] && EXCL=(--exclude-file="$EXCLUDES")
"$RESTIC" backup $DRY "${TAGS[@]}" "${EXCL[@]}" --exclude-caches --one-file-system "${ROOTS[@]}" >>"$LOG" 2>&1
rc=$?
summary=$(grep -E 'Added to the repository|processed .* files|snapshot [0-9a-f]+ saved' "$LOG" | tail -3 | tr '\n' ' ')
# exit 3 = some files unreadable, snapshot still written
if [ $rc -ne 0 ] && [ $rc -ne 3 ]; then say "FAILED (exit $rc). $summary See $LOG"; exit $rc; fi
[ -n "$DRY" ] && { rroh_log restic "dry run ok: $summary"; exit 0; }

# 4. retention: never on a guard-alert night
if [ $guard_rc -ne 3 ]; then
    "$RESTIC" forget --tag "$TAG" --keep-daily "$KEEP_D" --keep-weekly "$KEEP_W" --keep-monthly "$KEEP_M" >>"$LOG" 2>&1
    [ "$(date +%u)" = 7 ] && "$RESTIC" prune --max-unused 5% >>"$LOG" 2>&1
fi

# 5. integrity
if [ "$(date +%d)" = 01 ]; then
    "$RESTIC" check --read-data-subset=2% >>"$LOG" 2>&1 || say "restic check (2% read) FAILED, see $LOG"
elif [ "$(date +%u)" = 7 ]; then
    "$RESTIC" check >>"$LOG" 2>&1 || say "restic check FAILED, see $LOG"
fi

say "ok: $summary | guard: $(echo "$guard_json" | head -c 200)"
exit 0
