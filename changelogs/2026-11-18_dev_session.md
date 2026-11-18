# Dev Session — 2026-11-18 Session 01

**Agent:** dev
**Project:** rro-harness
**tmux Session:** dev-1 (manager-deployed)
**Backend:** claude (Opus 5.5), with 4 parallel sub-agents for harness modules
**Started:** 21:47 UTC
**Ended:** 22:15 UTC

## Task Briefing Received
Build a public, templated showcase of the Telegram + agent-CLI harness from the production
manager repo and an older minimal version: core (bridge, MCP, loop, session windows, backup +
watchdog, reply-to), 14 harness modules, optional semantic retrieval, adapters, config/env
examples, scrub check + CI, tests, changelog. No remote, no push.

## Summary
All deliverables built and committed in 11 local commits on `main`. 195 synthetic tests pass,
scrub check clean (local denylist + generic + gitleaks), quickstart verified against a scratch
config with a fake backend. Details of what's included, stubbed and open:
`changelogs/2026-11-18_initial_build.md`.

## Deliverables Status
- [x] README (architecture diagram, quickstart, module index)
- [x] core/ (bridge, MCP server, manager loop, session windows, backup bridge, watchdog, reply-to)
- [x] 14 harness modules with README + code + tests
- [x] optional/semantic_retrieval
- [x] adapters/ (README + backends.example.yaml)
- [x] config.example.yaml + .env.example, nothing hardcoded
- [x] scripts/scrub_check.sh + denylist example + GitHub Actions workflow
- [x] Tests pass, scrub clean, quickstart verified (real Telegram round trip not tested)
- [ ] Push / remote: intentionally not done (owner flips public after review)

## Work Log
| # | Action | Why | Result | Files |
|---|---|---|---|---|
| 1 | Read production bridge, MCP server, loop library, watchdog, backup scripts | Port core faithfully | Design: Python loop, factory-built bridge for testing | `core/` |
| 2 | Config loader + shell export, scrub check | Single config source; scrub before every commit | `core.config env` feeds bash | `core/config.py`, `core/lib.sh`, `scripts/scrub_check.sh` |
| 3 | Spawned 4 sub-agents (A–D) for harness modules with a shared brief | Parallelism | All four completed; outputs reviewed and committed per group | `harnesses/*`, `adapters/` |
| 4 | Wrote bridge/store/MCP/loop + tests | Core | 24 core tests | `core/*.py`, `tests/test_{bridge,mcp_server,manager_loop}.py` |
| 5 | Semantic retrieval module | Optional layer, designed around earlier OOM/lock incidents | Flat npz index, process-group timeout in loop | `optional/semantic_retrieval/` |
| 6 | Wired coordination-channel loop guard into the loop | Sub-agent B noted core didn't use it | Test added | `core/manager_loop.py` |
| 7 | Smoke-tested `core/start.sh` in tmux | Verify quickstart | Found 2 bugs (below), fixed | `core/lib.sh`, `core/start.sh`, `core/watchdog.sh` |

## Decisions Made
1. Manager loop ported to Python (was ~1,000 lines of bash): testable, same behavior, process-group kills.
2. `mcp<2` pinned: mcp 2.x renamed FastMCP.
3. MCP registration uses `uv run --directory`, not `--project` (`-m core...` needs the repo as cwd).
4. `getMe` moved out of the bridge lifespan: on a blocked network it hung startup.
5. `mem_guard.slice` default renamed to `rroh-agents.slice` to avoid overwriting an existing unit.
6. Source map for incident numbers cited in docs written to `data/source_map/rro-harness.yaml` (gitignored, local).

## Bugs found by smoke test
- tmux sessions don't inherit the caller's env, so `RROH_CONFIG` was lost: added `rroh_tmux_new` passing `-e`.
- The watchdog restarted a manager that hadn't written its first heartbeat yet: added a grace period counted from watchdog start.

## Blockers & Issues
None.

## Questions for Manager
See "Open questions" in `changelogs/2026-11-18_initial_build.md` (auto-commit default, slice
name, MCP support claims for Gemini/Kimi, commit author identity before going public).

## Open Items
- Real Telegram round trip with a throwaway test bot before publishing.
- Optional: port idle-hang detection and backend priority routing into the loop.
