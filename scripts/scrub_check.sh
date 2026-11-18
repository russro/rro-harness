#!/usr/bin/env bash
# Pre-commit / CI scrub: fail if anything identifying or secret is about to ship.
#
#   1. Generic checks (always): Telegram tokens, chat IDs, private keys, emails,
#      absolute home paths.
#   2. Local denylist (scripts/scrub_denylist.txt, gitignored): your real names,
#      hostnames, bot handles, bucket names. One extended regex per line,
#      case-insensitive. Start from scripts/scrub_denylist.example.txt.
#   3. gitleaks, if installed.
#
# Scans files git would commit (tracked + untracked, minus .gitignore).
# Usage: bash scripts/scrub_check.sh [--staged]   (exit 1 on any hit)

set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

DENYLIST="scripts/scrub_denylist.txt"
SELF_EXCLUDE='^scripts/scrub_denylist(\.example)?\.txt$'
fail=0

if [ "${1:-}" = "--staged" ]; then
    mapfile -t FILES < <(git diff --cached --name-only --diff-filter=ACMR | grep -Ev "$SELF_EXCLUDE")
else
    mapfile -t FILES < <(git ls-files -co --exclude-standard | grep -Ev "$SELF_EXCLUDE")
fi
# drop deleted-but-listed files
EXISTING=()
for f in "${FILES[@]}"; do [ -f "$f" ] && EXISTING+=("$f"); done
FILES=("${EXISTING[@]}")
[ "${#FILES[@]}" -eq 0 ] && { echo "scrub_check: no files"; exit 0; }

# The copyright holder's name in LICENSE is meant to be public: LICENSE skips the
# personal denylist (2.), never the generic secret checks (1.) or gitleaks (3.).
DENYLIST_EXEMPT='^LICENSE$'
mapfile -t DENY_FILES < <(printf '%s\n' "${FILES[@]}" | grep -Ev "$DENYLIST_EXEMPT")
CHECK_FILES=("${FILES[@]}")

ALLOW='scrub:allow|@([a-z0-9-]+\.)*example\.(com|org|net)|@users\.noreply\.github\.com'

check() {  # check <label> <grep -E pattern> [extra grep args]
    local label="$1" pattern="$2"; shift 2
    local hits
    hits=$(grep -nIE "$@" -e "$pattern" -- "${CHECK_FILES[@]}" 2>/dev/null \
        | grep -Ev "$ALLOW" || true)
    if [ -n "$hits" ]; then
        echo "FAIL [$label]"
        echo "$hits" | head -20 | sed 's/^/    /'
        fail=1
    fi
}

# --- generic checks ----------------------------------------------------------
check "telegram-token"   '[0-9]{8,10}:[A-Za-z0-9_-]{35}'
check "telegram-chat-id" '(^|[^0-9])-100[0-9]{10}([^0-9]|$)'
check "private-key"      '-----BEGIN [A-Z ]*PRIVATE KEY-----'
check "email"            '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' -i
check "home-path"        '/(home|Users)/[a-z][a-z0-9_-]+/' -i

# --- local denylist ----------------------------------------------------------
if [ -f "$DENYLIST" ]; then
    CHECK_FILES=("${DENY_FILES[@]}")
    while IFS= read -r pat || [ -n "$pat" ]; do
        [[ -z "$pat" || "$pat" =~ ^# ]] && continue
        check "denylist:$pat" "$pat" -i
    done < "$DENYLIST"
    CHECK_FILES=("${FILES[@]}")
else
    echo "warn: $DENYLIST missing — copy scripts/scrub_denylist.example.txt and fill in your own terms"
fi

# --- gitleaks ----------------------------------------------------------------
if command -v gitleaks >/dev/null 2>&1; then
    # stdin mode so gitignored dirs (.venv, data/, logs/) are never scanned
    if ! cat -- "${FILES[@]}" | gitleaks stdin --no-banner --redact -l warn >/dev/null 2>&1; then
        echo "FAIL [gitleaks] — inspect with: gitleaks dir <file> --no-banner --redact -v"
        fail=1
    fi
else
    echo "warn: gitleaks not installed, skipped"
fi

if [ "$fail" -eq 0 ]; then
    echo "scrub_check: clean (${#FILES[@]} files)"
fi
exit "$fail"
