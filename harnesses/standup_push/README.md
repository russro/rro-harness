# Standup and push protocol

**Problem.** With a dozen agents committing across repos, nobody knew each morning what had moved, what was stuck, or what sat uncommitted. "Push everything" was one vague request that agents did differently every time: one giant commit, a `git push` that hung forever, or no backup of the gitignored data at all.

**Pattern.** Split each ritual into a deterministic script that gathers facts or does mechanical steps, and a short prompt where the manager adds judgement.

```
standup.sh (cron)  ─► standup.py: git log / tmux / hygiene / TODO+ideas / disk ─► state/standup/standup_<date>.md
                   └► POST /api/send {"wake": true}: "input ready at <file>, post the report"
                                                     ─► manager reads it, posts ≤15 lines

push (on request)  ─► manager: docs, index, chunked commits with real messages
                   └► push.sh: tmux clean → hygiene gate → index_cmd → [--auto-commit] → timeout'd push → restic_backup.sh
                                                                                         └► backup_guard.py first
```

## Files
| File | Purpose |
|---|---|
| `standup.py` | assembles the standup input file (no LLM) |
| `standup.sh` | cron entry: run `standup.py`, wake the manager (`--direct` posts raw facts instead) |
| `push.sh` | mechanical push protocol, one summary message at the end |
| `restic_backup.sh` | nightly restic snapshot, guard, retention, integrity checks |
| `backup_guard.py` | manifest diff: mass deletion / truncation / total shrink → exit 3 |
| `databases.py` | consistent SQLite copies before the backup; `drill` restores them and checks each one |

## Setup
Config sections `standup`, `push`, `backup_restic` (see `config.example.yaml`); repos default to every git repo under `deploy.projects_root`. Secrets in `.env`: `RESTIC_PASSWORD` plus backend keys (`B2_ACCOUNT_ID`, `B2_ACCOUNT_KEY`, or your backend's).

```bash
restic -r b2:my-bucket:my-project init        # once
bash harnesses/standup_push/restic_backup.sh --dry-run
bash harnesses/standup_push/push.sh --dry-run
# crontab
0 8 * * 1-5 cd ~/rro-harness && bash harnesses/standup_push/standup.sh >> logs/standup_cron.log 2>&1
30 2 * * *  cd ~/rro-harness && bash harnesses/standup_push/restic_backup.sh >> logs/restic_cron.log 2>&1
```

## Prompt snippets
Manager `AGENTS.md`, push protocol:
```text
## Push protocol
When the user says "push", "push repos" or "push protocol", run the full sequence:
1. Tmux clean: kill dead agent sessions (agent exited, shell left).
2. Repo clean: delete temp files and __pycache__; run the repo hygiene check and fix
   every FAIL (git rm -r --cached <path>) before committing anything.
3. Docs: update learnings / docs that changed with today's work.
4. Index: rebuild index files (learnings index etc.).
5. Chunked commits: group related changes into separate commits with real messages.
   Never one giant commit. Don't commit files another agent is still editing.
6. Push with `timeout 30 git push`. Never a bare `git push`.
7. Backup: bash harnesses/standup_push/restic_backup.sh
Both the git push AND the backup are required: git holds code and docs, the backup holds
the gitignored data. Then run harnesses/standup_push/push.sh --no-backup for anything
you missed, and post its summary.
```
The wake message `standup.sh` sends (the manager sees it as a user message):
```text
[standup] Daily standup input is ready: <file>
Read it and post the standup report. Format: what moved (per repo, one line), agents
running and anything stuck (>24h or no progress), FAIL/DIRTY repo lines verbatim, top
TODO items, ideas touched, the disk line verbatim (flag ⚠️). Then 'Needs you:' with
decisions only the user can make. Under 15 lines. Do not fix anything during standup.
```

## Failure modes
- **`git push` hung an agent session indefinitely.** The `gh` credential helper waits for a TTY that agents don't have. Fix: `timeout 30 git push` everywhere, in prompts and in `push.sh`.
- **The old mirror-style backup copied damage over the good copy.** `rclone sync` makes the remote match local, so a deleted or truncated file is deleted or truncated in the backup on the next run. Fix (2026-09-16): restic snapshots; earlier snapshots are immutable.
- **Silent data loss between snapshots.** Snapshots keep history but nobody looks at them. Fix: `backup_guard.py` diffs a size manifest every night and alerts on >2000 files gone, >5 GB gone, any file ≥1 MB shrunk to ≤10%, or total bytes down >20%. The snapshot still runs (tagged `guard-alert`), but `forget`/`prune` are skipped that night so the good snapshots cannot age out.
- **One good copy left, with no backup of it (10-13).** After an approved dedup of two copies of a trained model, the survivor was the right one, but its path was on the backup's exclude list and the snapshots only held the corrupt copy. Fix (prompt rule): before any `rm` that follows an approval, confirm the surviving copy is covered by the backup (check excludes) and keep the losing copy, renamed, until the next snapshot covers the winner.
- **A cache migration could not be verified after the fact (10-05).** The source was deleted and nothing recorded sizes. Fix: migrations log `du -s --apparent-size` and file counts before the copy, after it, and before deleting the source.
- **Standup depended on bots self-reporting.** The production standup asked each bot in the channel to report, waited up to 5 minutes, matched replies by keyword, and had a cheap model compile whatever arrived; a slow bot became "(no report received)". Fix: the facts (git, tmux, hygiene, disk) come from a script; the model only ranks and phrases them.
- **Guardrails that act quietly.** In production a background downloader pauses itself below 150 GB free; its one-line state (`PAUSED: X G free < 150G`) is required verbatim in every standup so the pause is seen. Here: the disk line, with ⚠️ under `standup.disk_min_free_gb`.
- **Auto-commits swept in secrets and logs.** Fix: `push.commit_exclude` (`.env`, keys, `*.log`, `logs/`, caches) and the hygiene gate: a repo that tracks agent artifacts is skipped entirely and reported as ❌.

Not included: automatic large-file recovery on push (the production setup had a `safe_push.sh` that untracked files over GitHub's 100 MB limit and retried). If a push fails, `push.sh` reports it and moves on.
