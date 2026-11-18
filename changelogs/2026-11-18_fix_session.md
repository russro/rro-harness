# Fix Session — 2026-11-18 Session 01

**Agent:** fix
**Project:** rro-harness
**tmux Session:** fix-1
**Backend:** claude (opus)

## Task Briefing Received
Fix the pre-publication audit findings: all blockers (#1-5), all should-fixes (#6-20), cheap
nits (#22-29), skip #21. Tests for every fix, clean-clone pytest, scrub check, chunked commits,
then rewrite every commit's author/committer to the GitHub noreply address. No remote, no push.

## Summary
All findings except #21 are fixed; per-finding detail is in `changelogs/2026-11-18_audit_fixes.md`.
The bridge API now needs a bearer token and a localhost Host header, and the README opens with a
security model. History is rewritten to `russro <105632860+russro@users.noreply.github.com>`.
247 tests pass in the working tree and in a fresh clone; `scrub_check.sh` passes.

## Deliverables Status
- [x] Blockers #1-5 (LICENSE, .gitignore + preds.csv, history rewrite, bridge auth, security docs)
- [x] Should-fix #6-20
- [x] Nits #22-29; #21 skipped (owner's call)
- [x] pytest for every testable fix: 195 → 247 tests
- [x] Clean clone `~/scratch/harness_pub/clean_clone2`: 247 passed
- [x] `scripts/scrub_check.sh` passes
- [x] Author/committer rewrite verified with `git log --format='%ae %ce' | sort -u`
- [x] Audit report moved to `docs/audits/AUDIT_2026-11-18.md` and committed

## Work Log
| # | Action | Why | Result | Files |
|---|--------|-----|--------|-------|
| 1 | LICENSE, pyproject license, anchored .gitignore | #1 #2 | test_shipped_example_validates passes on clone | LICENSE, .gitignore, preds.csv |
| 2 | config.py helpers: bridge_url, bridge_headers, ensure_bridge_token, .env precedence | #4 #14 #15 #26 #28 | one derivation for URL and token | core/config.py |
| 3 | Bridge middleware (auth + Host), chunking, safe names, user allowlist, chat-scoped lookups, dedup lock | #4 #7 #11 #12 #13 #23 | 20 new bridge tests | core/bridge.py, core/store.py |
| 4 | All clients send the token; lib.sh `rroh_bridge_curl`, `rroh_send`, `rroh_tmux_kill`; core/notify.sh | #4 #8 #16 | token never on argv | core/lib.sh, core/notify.sh, harnesses/* |
| 5 | Manager loop: main-loop heartbeat, after_id stop check, pid cleanup, bare stop | #9 #10 #24 | process-group kill tests | core/manager_loop.py |
| 6 | Hermetic conftest; watchdog + lib.sh tests with fake tmux/curl | #22 | repo logs/ no longer touched by tests | tests/conftest.py, tests/test_core_config.py |
| 7 | README security model, quickstart, manager prompt untrusted-input rules | #5 #17 #27 | | README.md, core/README.md, core/prompts/manager_prompt.md |
| 8 | rworker allowlist hardening + cancel | #6 #20 | bypass closed; cancel kills grandchildren | harnesses/remote_worker/* |
| 9 | supervisor exact DONE, timeout 25; DAG alert dedupe; deploy_agent signal traps; guard --no-save | #18 #19 #25 #29 | | harnesses/* |
| 10 | Provenance labels and design-note rewrites | #20 #29 | | harness READMEs |
| 11 | Clean clone + live bridge smoke (port 18453, fake token, relay to a dead port) | verify | health 200 with service id, no token 401, bad Host 403, token 200 | ~/scratch/harness_pub/clean_clone2 |
| 12 | Smoke found notify.sh returning 0 on `success:false` | bug | fixed + tested | core/lib.sh |
| 13 | Bundle backup, `git filter-repo --mailmap`, repo-local user.email | #3 | all 24 commits noreply; old address in 0 objects | .git |

## File Inventory
| Action | File | Notes |
|--------|------|-------|
| Created | `LICENSE`, `core/notify.sh`, `tests/test_core_config.py` | |
| Created | `changelogs/2026-11-18_audit_fixes.md`, this file | |
| Moved | `AUDIT_2026-11-18.md` → `docs/audits/AUDIT_2026-11-18.md` | now tracked |
| Modified | `core/{bridge,config,store,mcp_server,manager_loop}.py`, `core/{lib,start,watchdog}.sh`, `core/README.md`, `core/prompts/manager_prompt.md` | |
| Modified | `README.md`, `CONTRIBUTING.md`, `adapters/README.md`, `.env.example`, `config.example.yaml`, `.gitignore`, `pyproject.toml` | |
| Modified | `harnesses/{remote_worker,supervisor,agent_dag,deploy_agent,standup_push,coordination_channel,tgwrap,memory_learnings,usage_gate,source_mapping}/*` | |
| Modified | `tests/{conftest,test_bridge,test_mcp_server,test_manager_loop,test_remote_worker,test_supervisor,test_agent_dag,test_deploy_agent,test_standup_push}.py` | |
| Created (outside repo) | `~/scratch/rro-harness/pre_rewrite_2026-11-18.bundle` | full pre-rewrite history; contains the old email |

## Decisions Made
1. One `BRIDGE_TOKEN` for primary and backup bridges; the bridge refuses to start without it rather than running open.
2. `TELEGRAM_BRIDGE_URL` kept as a runtime override (the loop sets it so a backup loop's agents reach the backup bridge) but removed from `.env.example` and the adapter configs.
3. `.env` wins over the shell in both Python and bash, matching the existing bash behaviour.
4. Channel posts (no `from`) bypass `TELEGRAM_ALLOWED_USER_IDS`: only channel admins can post there.
5. Implemented rworker `cancel` (cheap with setsid); removed the agent_dag footer claim rather than generating briefings.
6. Restart sentinel stays between-invocation only; documented why instead of killing a running agent.
7. Changelogs avoid internal session names so they pass the scrub denylist.

## Blockers & Issues
None.

## Questions for Manager
- Rename away from `rro`/`RROH_` (#21)?
- Delete or scrub `changelogs/2026-11-18_audit_session.md` (uncommitted, fails scrub)?
- Delete `~/scratch/rro-harness/pre_rewrite_2026-11-18.bundle` once you're happy with the rewrite?

## Open Items
- Create the GitHub repo and push (not done, per instructions); CI will run pytest, scrub and gitleaks.
