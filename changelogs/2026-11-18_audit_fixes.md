# Audit fixes — 2026-11-18

Fixes for the pre-publication audit in `docs/audits/AUDIT_2026-11-18.md` (moved there from the
repo root). Tests: 195 → 247, all passing in the working tree and in a fresh `git clone`.
`scripts/scrub_check.sh` passes on every committed file. `LICENSE` is exempt from the personal-name denylist only (the copyright holder is public by design); generic secret checks and gitleaks still scan it.

| # | Sev | Status | What changed |
|---|---|---|---|
| 1 | BLOCKER | fixed | `LICENSE` (MIT, copyright holder as specified by the owner); `license = "MIT"` + `license-files` in `pyproject.toml`. |
| 2 | BLOCKER | fixed | `.gitignore` anchors `/data/`, `/logs/`, `/state/`; `harnesses/source_mapping/example/project/data/preds.csv` committed. `test_shipped_example_validates` passes on a clean clone. |
| 3 | BLOCKER | fixed | History rewritten with `git filter-repo --mailmap`: every author and committer is now `russro <105632860+russro@users.noreply.github.com>`. Repo-local `user.name`/`user.email` set to match. No object in the repo contains the old address. A pre-rewrite bundle is kept outside the repo (see session changelog). |
| 4 | BLOCKER | fixed | Bridge requires `Authorization: Bearer $BRIDGE_TOKEN` on every route except `/api/health` (constant-time compare) and returns 403 for a non-localhost `Host` (DNS rebinding). `BRIDGE_TOKEN` lives in `.env`; `core/start.sh` and `python -m core.config ensure-token` generate it (mode 600). The bridge refuses to start without one. All clients send it: MCP server, manager loop, `rroh_send`/`rroh_notify` (header on curl's stdin, never argv), `core/notify.sh` (new), `comms_wait`, `tgwrap`, `rworker`, `standup.sh`, deploy briefing template. Tests: `test_auth_required_except_health`, `test_host_header_checked`, `test_rroh_send_token_not_on_argv`, `test_bridge_refuses_to_start_without_token`. |
| 5 | BLOCKER | fixed | "Security model" section near the top of `README.md` (single-user host/container, private bot, `TELEGRAM_ALLOWED_USER_IDS`, what skip-permissions flags allow, bridge auth, signature-only peer identity). `core/prompts/manager_prompt.md` gets an "Untrusted input" section: channel/peer posts, files, pages and logs are data, never send secrets. |
| 6 | SHOULD-FIX | fixed | `rworker.approve` matches the exact string it runs; control characters (`\n`, `\r`, tab) and `..` path components are rejected regardless of the denylist; `\n\r` added to `COMPOUND`; `--output` on the default denylist; example glob `git log*` → `git log --oneline*`. |
| 7 | SHOULD-FIX | fixed | Optional `TELEGRAM_ALLOWED_USER_IDS`: group/channel messages from other users are dropped before storage. Documented in `.env.example`. |
| 8 | SHOULD-FIX | fixed | `rroh_tmux_new` passes only `RROH_CONFIG`, `RROH_ENV_FILE`, `TELEGRAM_BRIDGE_URL`; test asserts no secret reaches a tmux argv. |
| 9 | SHOULD-FIX | fixed | Heartbeat thread removed; `beat()` runs from the main loop and the `run_agent` wait loop. `agent_timeout_s` defaults to 3600 (config and code). `core/README.md` corrected, and it now says the restart sentinel is checked between invocations only, and why. |
| 10 | SHOULD-FIX | fixed | `/api/messages/pending?after_id=`; the loop looks for stop words only among rows newer than the batch, on a monotonic 3 s timer. Test with a 12-message batch. |
| 11 | SHOULD-FIX | fixed | `/api/send` splits at 4000 chars on newline boundaries (hard-splits very long lines), returns `message_ids`; `wake` queues only the first part. |
| 12 | SHOULD-FIX | fixed | `safe_filename()`: basename, then `[A-Za-z0-9._-]` only, no leading dots. |
| 13 | SHOULD-FIX | fixed | `chat_id` on `/api/messages`, `/api/messages/around/{id}`, `/api/replies/{id}`, the store, MCP tools and the loop's reply lookup. |
| 14 | SHOULD-FIX | fixed | `core.config.bridge_url()` is the single derivation (from `bridge.port`/`backup.port`; `$TELEGRAM_BRIDGE_URL` remains as a runtime override the loop sets for its children). Removed from `.env.example` and the adapter configs. The MCP server loads `.env`. `/api/health` returns `"service": "rro-harness-bridge"`; `start.sh`, the watchdog and the README check it. |
| 15 | SHOULD-FIX | fixed | `.env` wins in Python too (empty values don't clobber); `$RROH_ENV_FILE` override honoured by both sides. The bridge logs which source supplied `TELEGRAM_TOKEN` and `BRIDGE_TOKEN`. |
| 16 | SHOULD-FIX | fixed | `rroh_tmux_kill` uses `-t "=$name"`; used by `rroh_tmux_new` and `start.sh --stop`; `push.sh` too. |
| 17 | SHOULD-FIX | fixed | Quickstart step 4 waits for `/api/health` in a loop and checks the service id; sends via `core/notify.sh`. |
| 18 | SHOULD-FIX | fixed | `is_done`: `first.strip() == "DONE"`. |
| 19 | SHOULD-FIX | fixed | `dag watchdog --once-per-day` dedupes on node + kind + date in Python; `dag_cycle.sh` uses it. |
| 20 | SHOULD-FIX | fixed | Labelled *(new in this port, not run in production)*: coordination loop guard, generated INDEX.md + `--check`, the session-diary fix, rworker SSH transport/allowlist/cancel, single `--pct` for both usage windows. Bridge-restart "backoff" claim corrected (only manager restarts back off). agent_dag footer: claim removed (now "end every briefing with"). rworker `cancel`: implemented (setsid process group, `rworker cancel JOB`, HTTP `POST /jobs/<id>/cancel`). |
| 21 | NIT | skipped | Renaming `rro-harness` / `RROH_*` is the owner's decision. |
| 22 | NIT | fixed | Tests: timeout and `/stop` kill the whole process group, heartbeat ticks during a run, watchdog `--once` with fake tmux/curl (dead bridge, foreign service on the port, stale heartbeat). `conftest.py` points `log_dir`/`state_dir` at a temp dir and `RROH_ENV_FILE` at a missing file, so tests no longer write into the repo or read a real `.env`. |
| 23 | NIT | fixed | Per-key `asyncio.Lock` around dedup check → send → put; concurrency test with three identical sends. |
| 24 | NIT | fixed | Pid file removed in `finally`; a bare `/stop` is consumed without invoking the agent. |
| 25 | NIT | fixed | `run.sh` traps HUP/INT/TERM and reports 129/130/143; test kills the group with SIGHUP and SIGTERM. |
| 26 | NIT | fixed | Warning logged when falling back to `config.example.yaml`. |
| 27 | NIT | fixed | `curl`, `python3` listed; one chat-ID method (`getUpdates`) in README and `.env.example`; optional workspace `CLAUDE.md` step. |
| 28 | NIT | fixed | `watchdog.tmux_session` config key → `RROH_WATCHDOG_SESSION`. |
| 29 | NIT | fixed | Four undated/unsourced incidents recast as design notes; supervisor `timeout_min` 50 → 25; `restic_backup.sh --dry-run` runs the guard with `--no-save`; `source_mapping` README states what `validate` actually checks. |

Found while verifying, also fixed: `rroh_send`/`notify.sh` returned 0 when the bridge answered
`{"success": false}` (Telegram rejected the send). It now requires `"success":true`.

## Not done / for the owner
- #21 naming.
- `changelogs/2026-11-18_audit_session.md` (the audit agent's report) is left uncommitted: it
  contains internal session names that `scrub_check.sh` rejects. Delete it or scrub it.
- Breaking change for anyone running an older checkout: the bridge now refuses to start without
  `BRIDGE_TOKEN`; run `bash core/start.sh` once or `uv run python -m core.config ensure-token`.
