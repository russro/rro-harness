# Mem guard

**Problem.** One runaway agent job (a training script, an indexer, a dataloader with too many workers) fills host RAM. The kernel's global OOM killer then picks a victim anywhere on the box (the Telegram bridge, the manager loop, your editor), or the box swaps until it stops responding.

**Pattern.** Put every agent in a cgroup with a hard memory cap, nested under one shared cap for all agents.

```
user-manager (user@<uid>.service)
├─ agents.slice            MemoryMax=total_max (90G)   all agents together
│  ├─ mg-exp1-....scope    MemoryMax=per_agent_max (48G)
│  └─ mg-exp2-....scope    MemoryMax=32G (--max)
└─ everything else         bridge, manager loop, shell: outside the slice, never charged
```

The kernel enforces both caps. A scope over its cap gets an OOM kill inside that scope only. If all agents together pass the slice cap, the kill lands inside the slice. Swap is off for both (`MemorySwapMax=0`), so a runaway job dies quickly instead of swapping the box into a crawl. A cgroup holds every descendant, including processes that double-forked or were orphaned, so nothing escapes the cap.

A start gate refuses to launch (exit 75) when `MemAvailable` is already below `min_free_gb`.

## Files
| File | Purpose |
|---|---|
| `mem_guard.py` | size parsing and validation, slice unit rendering, `systemd-run` argv, start gate, cgroup status reader, CLI |
| `mem_guard.sh` | wrapper for shell callers; keeps the caller's cwd and strips the harness venv from the launched command's env |

## Setup
Config (`mem_guard:`): `slice`, `total_max`, `per_agent_max`, `min_free_gb`. Sizes use systemd syntax with base-1024 units (`512M`, `48G`, `1.5T`) or `infinity`. A `per_agent_max` above `total_max` is rejected.

```bash
harnesses/mem_guard/mem_guard.sh setup --dry-run      # show the unit
harnesses/mem_guard/mem_guard.sh setup                # write ~/.config/systemd/user/<slice>, daemon-reload
loginctl enable-linger "$USER"                        # so cron/ssh/tmux sessions get a user manager

# launch an agent (in your deploy script, as a prefix)
harnesses/mem_guard/mem_guard.sh run --name agt-my-project-exp-1 -- claude -p "..."
harnesses/mem_guard/mem_guard.sh run --max 16G --min-free 20 --name quick-eval -- python eval.py

harnesses/mem_guard/mem_guard.sh status
# agents.slice: 60.0G / 90.0G (67%)  oom_kills=1
#   mg-agt-my-project-exp-1-...scope   58.0G / 48.0G   peak=47.0G procs=3 oom_kills=1
```

`run` exits 75 when below the free-memory floor (the launcher can retry later), 2 on bad sizes. If `systemd --user` is unreachable it logs a warning and runs uncapped; pass `--strict` to refuse instead.

Sizing used in the production setup: 124 GB box, 90G for all agents, 48G per agent, 30G free required to start. That leaves about 34G for the OS, bridges and manager loops.

## Prompt snippets
Appended to every agent briefing by the deploy script:

```
You run under a 48G RAM cap (mem_guard, 90G total for all agents). Exceeding it gets your
whole process tree OOM-killed. Size worker pools and in-memory datasets to fit; stream or
shard instead of loading everything. If a job gets killed with exit 137, it hit the cap:
reduce memory, don't retry the same command.
```

## Failure modes
- **Box hang from two big jobs.** 2026-09-30: training processes (~65G) and another agent's analysis job (60-75G) ran together on a 124 GB box and hung it. Fix: this harness. Every agent launch goes through `run`, with a per-agent cap and the shared slice cap.
- **Background indexer took the box down three times in a day.** 2026-09-15: a memory-index reindex ran after each manager turn, once from the primary manager and once from the backup. The two runs reached 63 GB and 58 GB RSS and tripped the global OOM killer three times that day. Fix: the feature was turned off by default until its growth was bounded. Run anything like it under `run --max` so a repeat kills only the indexer.
- **`timeout` killed the wrapper, not the worker.** `timeout 120 uv run python x.py` signals `uv`; the real Python is its child, gets orphaned, and keeps running past the deadline. Fix: `setsid timeout --kill-after=30 ...` for the deadline. The cgroup also still contains the orphan, so it stays under the cap and shows up in `status`.
- **Orphaned worker pools.** 2026-11-09: 29 joblib/loky workers (PPID 1, about 3 days old, ~4 GB RSS together) were left behind after their parent died, found only by a manual sweep (`pgrep -af popen_loky_posix`, check PPID 1). Fix: `status` lists scopes with their process count; a scope whose agent has exited but still shows procs has orphans.
- **systemd --user unreachable from cron (design).** Without a user session `systemd-run --user` fails (`XDG_RUNTIME_DIR` unset, no user manager). Fix: `loginctl enable-linger`; the script sets `XDG_RUNTIME_DIR` itself, and falls back to uncapped with a logged warning (or refuses with `--strict`).
- **Live slice keeps the old limit after editing the unit (design).** `daemon-reload` does not change limits on an already-running slice. Fix: `setup` also runs `systemctl --user set-property --runtime <slice> MemoryMax=...`.
- **Agent inherits the harness venv (found while building this).** `uv run` puts the repo's `.venv/bin` first on `PATH` and sets `VIRTUAL_ENV`, so an agent launched through the wrapper would run `python` from the harness env instead of its project's. Fix: `run` strips both before `exec`.
