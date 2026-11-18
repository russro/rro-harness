# GPU lease

**Problem.** Several agents launch jobs on the same GPU nodes. Each one checks `nvidia-smi`, sees a free card, and launches. Two agents see the same free card a minute apart and both launch on it; the later job's memory pushes the earlier one into CUDA OOM.

**Pattern.** A small SQLite lease table, one row per card: `(node, gpu) -> holder until expires_at`. Agents acquire before launching, renew at job boundaries, release when done. Acquire runs in `BEGIN IMMEDIATE`, so concurrent acquirers serialize on SQLite's write lock and exactly one wins. Expired leases are free for anyone; a cron `reap` cleans them up.

```
agent A: acquire gpu-node-1:3 ─► OK      ─► launch ─► renew ... ─► release
agent B: acquire gpu-node-1:3 ─► DENIED held by A until 14:10Z ─► pick another card
```

Leases are advisory. They only protect against agents that also take leases.

## Files
| File | Purpose |
|---|---|
| `gpu_lease.py` | `LeaseDB` (acquire / renew / release / reap / list / free, plus a `lease_log` audit table) and the CLI |

## Setup
Config: nodes and GPU counts from `hosts.gpu_nodes` (`name`, `gpus`); `gpu_lease:` section:

| Key | Meaning |
|---|---|
| `db` | SQLite path. Must be on a local disk shared by all agents; SQLite locking is unreliable on NFS |
| `default_ttl_s` | lease length if `--ttl` is not given |
| `max_ttl_s` | longer requests are clamped to this (0 = no clamp) |
| `max_per_holder` | live leases per holder (0 = unlimited) |

```bash
G="uv run python harnesses/gpu_lease/gpu_lease.py"
$G free --node gpu-node-1
$G acquire --node gpu-node-1 --gpu 3 --holder my-project-sweep --ttl 4h --note "lr sweep"
$G renew   --node gpu-node-1 --gpu 3 --holder my-project-sweep
$G release --node gpu-node-1 --gpu 3 --holder my-project-sweep
$G list --all
```

`--holder` defaults to `$RROH_AGENT_NAME`; set it per agent in the deploy script. Cron for expired leases:

```cron
*/5 * * * * cd ~/projects/rro-harness && uv run python harnesses/gpu_lease/gpu_lease.py reap >> logs/gpu_lease_reap.log 2>&1
```

The DB lives on the machine running the agents, not on the GPU nodes. Agents ssh to the nodes to launch; the lease table never leaves the manager box.

**Not included.** The production setup also had per-agent "floor" cards (owned without a lease, reclaimable from borrowers), a priority order for contested cards, and an idle reaper that sampled `nvidia-smi` over ssh and dropped leases whose card had been free for 20 minutes. Those depend on your cluster policy; add them on top of `LeaseDB` if you need them.

## Prompt snippets
From the agent briefing:

```
GPUs on gpu-node-*: lease every card before you launch on it.
  uv run python harnesses/gpu_lease/gpu_lease.py acquire --node N --gpu I --holder $RROH_AGENT_NAME --ttl 6h
DENIED means someone else has it: pick another card or wait. Never launch on a card you don't hold.
Before launching, also check nvidia-smi on that card: a lease does not stop processes from
users who don't use the lease table. If another user's process is on it, wait. Never kill,
signal or renice another user's process.
Renew at a job boundary. Release the moment the job ends. If renew says expired, acquire again
and check nvidia-smi first: someone may have taken the card in between.
Timestamps from the tool are UTC. Cluster logs may be local time: convert before comparing.
```

## Failure modes
- **Borrower OOM'd the owner's jobs.** 2026-11-07: an agent's job chain checked a card was idle, then waited. Another agent borrowed the card in that gap. Two of the owner's builds then failed with "no memory for cache blocks". An idle check is not a reservation. Fix: acquire is the only claim; the job launches only after `OK`.
- **Reclaimed card turned real jobs into bogus failures.** 2026-11-12: an agent borrowed two idle cards from another agent's allotment and launched 13B-parameter jobs. The owner took the cards back, and three jobs OOM'd within a minute each. They wrote "model too big" failure records, which would have marked those models permanently failed. Fix: borrowed (short-lease) cards only for small jobs; OOMs that happen while contending for a card are archived, not counted as model failures.
- **Another user's process on our card.** 2026-11-14: a 19 GB process from a user outside the lease system sat on one of our cards, and five jobs in a row OOM'd at load. Leases can't see this. Fix: the briefing says to check `nvidia-smi` memory before each launch, stop at a row boundary, and wait. Nobody kills other users' processes.
- **One agent hoarding cards.** At bootstrap one agent held four borrowed cards against a cap of three. Fix: `max_per_holder` refuses new leases past the cap (re-acquiring a card you already hold is not counted).
- **Leases outliving their jobs.** Cards stayed leased and idle after jobs ended; on 2026-11-08 the production setup added a reaper that released leases idle for 20 minutes. Fix here: every lease has a TTL (6h default, clamped by `max_ttl_s`), `renew` refuses to revive an expired lease, and `reap` runs from cron.
- **Hand-edited lease file.** The production version kept leases in a JSON file guarded by `flock`, which only works if every writer takes the lock. The ops protocol had to say "the helper is the only allowed writer; don't hand-edit the JSON". Fix here: SQLite with WAL, `busy_timeout`, and `BEGIN IMMEDIATE` around every read-modify-write. `test_concurrent_acquire_exactly_one_wins` races 12 connections for one card.
- **Clock confusion.** Agents compared cluster-local log times against UTC and misjudged how long a job had run by 7 hours. Fix: the table stores epoch seconds and the CLI prints UTC with a `Z`.
