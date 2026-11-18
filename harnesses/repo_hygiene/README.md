# Repo hygiene

**Problem.** Agents leave files behind: session dumps, rendered task briefings, `nohup.out`, stream logs, local settings. A `git add -A` from any agent then commits them, and a public push leaks them. Separately, work piles up uncommitted because each agent assumes another one owns it.

**Pattern.** One read-only check, run by the standup and as the gate in the push protocol:

- **FAIL**: a tracked path matches an artifact pattern (`.agent-sessions/`, `nohup.out`, `logs/streams/`, `*.stream.jsonl`, `*.log`, `__pycache__/`, `*.pyc`, `settings.local.json`, `CLAUDE.local.md`, `.DS_Store`). Exit 1.
- **WARN**: `TASK_BRIEFING*.md` tracked at the repo root (some repos keep briefings on purpose).
- **DIRTY**: tracked edits older than `stale_hours` and untracked non-ignored files, grouped by a guessed owner. Edits newer than that are left out, since an agent is probably still on them. Report only.
- `--fix-ignore` appends the missing ignore lines to `.gitignore`. It never untracks or deletes; `git rm -r --cached <path>` stays a deliberate step.

```
$ uv run python -m harnesses.repo_hygiene.hygiene
FAIL my-project: 3 tracked artifacts (fix: git rm -r --cached <path>)
  .agent-sessions/s1.json
  logs/streams
  nohup.out
WARN my-project: root briefings tracked: TASK_BRIEFING.md
DIRTY my-project: 1 modified >24h (dev-agent 1); 12 untracked (? 12)
  M src/train.py [dev-agent]
  ?? results/ (11)
dirty-check: 3/4 repos clean
```

## Files
| File | Purpose |
|---|---|
| `hygiene.py` | tracked-artifact check, `.gitignore` fixer, dirty report; CLI |

## Setup
Config section `repo_hygiene`: `stale_hours`, `owners` (`repo: [[glob, owner], ...]`), and optional overrides for `bad_patterns`, `warn_patterns`, `ignore_lines`. Repos default to every git repo under `deploy.projects_root`. Used by `harnesses/standup_push` (standup section and push gate).

## Prompt snippets
Line in the manager `CLAUDE.md` push protocol and standup:
```text
Run the repo hygiene check. Fix every FAIL (git rm -r --cached <path>, then commit)
and report it. Copy its DIRTY lines into the report as-is. Do not commit files that
belong to another agent; report them.
```
Line in every subagent briefing:
```text
Never commit TASK_BRIEFING.md, .agent-sessions/, nohup.out or logs. Stage files by
name, not with `git add -A`.
```

## Failure modes
- **Briefings piled up at a repo root.** A 2026-10-02 audit moved 52 tracked `TASK_*.md` files out of one repo's root into `docs/briefings/archive/`. Fix: WARN on root briefings, `TASK_BRIEFING*.md` in the default ignore lines.
- **Thousands of untracked files nobody owned.** Two repos had about 1,000 and 2,700 untracked files (2026-10-14): run outputs, orphaned modules that tracked code imported, stale state. After triage both were down to about 20. Fix: the DIRTY report with owner globs, shown in every standup, so the backlog never builds up silently again.
- **The audit itself interfered with running agents.** `git status` refreshes the index and takes `index.lock`, which can collide with an agent's commit. Fix: every git call runs with `GIT_OPTIONAL_LOCKS=0`.
- **Secret scanners drowned in false positives.** `gitleaks` over full history flagged 127 hits across three repos, all bibliography keys and model-alias `"key":` fields. Keep the artifact check pattern-based and cheap; run gitleaks separately (`scripts/scrub_check.sh` does) and allowlist the known false positives.
- **A conflict check gave a false "conflict".** `git merge-tree --write-tree` needs git ≥ 2.38; on 2.34 it prints usage and exits non-zero, so `&& echo CLEAN || echo CONFLICT` always said CONFLICT. Use the legacy three-argument form, or check `git --version` before relying on newer subcommands.
