# Agent DAG

**Problem.** Multi-stage agent pipelines (build → collect → analyze → write up) stalled overnight because nobody launched stage N+1 when stage N finished, and the "finished" signal itself was unreliable: agents exited with code 0 having produced nothing.

**Pattern.** A YAML spec lists nodes (one agent task each) with `depends_on`. A cron tick, with no LLM involved, computes each node's state from files on disk and launches the ready ones through `deploy_agent.sh`.

```
        cron */10 ─► dag_cycle.sh ─► dag.py scan --launch ─► deploy_agent.sh deploy <project> <role> @<briefing> --dir <project_dir>
                                  └► dag.py watchdog ─► Telegram (stuck / silent failure)
node state:  done      = `done` glob matches a file ≥ min_bytes (+ `verdict` line if set)
             deployed  = marker  <state_dir>/agent_dag/<dag>/<node>.deployed
             running   = tmux session <prefix>-<project>-<role>-* has a live agent process
             ready     = not done, not deployed, every dependency done
```

- **Done means a file, never a process.** Session gone + no done file = *silent failure*, reported, not retried.
- **Markers stop double launches.** The marker is written only after `deploy_agent.sh` returns 0. To relaunch a node, `dag.py reset SPEC NODE`.
- Capacity per DAG plus a per-tick launch cap. Cycles and unknown dependencies are rejected at load time.
- When every node is done the tick notifies once and writes `STOP`. Touch `STOP` yourself to halt a DAG.

## Files
| File | Purpose |
|---|---|
| `dag.py` | spec parsing, cycle detection, node states, ready set, launch, watchdog alerts; CLI |
| `dag_cycle.sh` | cron entry: validate, launch, alert (deduped per day), retire when all done |
| `example_dag.yaml` | five-node diamond-shaped example |

## Setup
Config section `agent_dag` (`deploy_script`, `capacity`, `max_launches_per_tick`, `grace_s`, `max_hours`) and `deploy.session_prefix`. Briefing paths and done globs are relative to the spec's `project_dir`. Optional per node: `backend`, `model` (passed to `deploy_agent.sh`), `max_hours`, `min_bytes`, `verdict`. The briefing becomes the task section of the `TASK_BRIEFING.md` that `harnesses/deploy_agent` renders.

```bash
uv run python -m harnesses.agent_dag.dag validate my_dag.yaml   # ok: 5 nodes, order: build collect ...
uv run python -m harnesses.agent_dag.dag status my_dag.yaml     # JSON per node
uv run python -m harnesses.agent_dag.dag scan my_dag.yaml       # dry: prints what it would launch
# crontab
*/10 * * * * cd ~/rro-harness && bash harnesses/agent_dag/dag_cycle.sh ~/projects/my-project/dag.yaml >> logs/agent_dag_cron.log 2>&1
```

## Prompt snippets
End every node's briefing file with a footer like this one (`dag.py` does not add it; the
briefing is passed to `deploy_agent.sh` as written):
```text
This briefing is self-contained. Do not assume anything from earlier stages beyond the
files named here.
You are a one-shot session. If you start a long run, poll it until it finishes; do not
end your turn before the results file exists.
Write your results to results/COLLECT.md. Its LAST line must be:
VERDICT: <pass|fail|partial> <one-line reason>
The pipeline treats the node as done only once that line exists.
Notify on start, on blockers, and on completion (send_message; if MCP is unavailable:
bash ~/rro-harness/core/notify.sh "[collector - my-project] <message>").
```

## Failure modes
- **Session exit is not completion.** An agent can exit 0 without writing anything, and a supervisor that equates exit with done moves on. Design: done is a file on disk; deployed + not running + no file past `grace_s` is flagged as a silent failure.
- **A half-written results file passed the size check.** A partial write can exceed any byte threshold. Fix: `verdict: "^VERDICT:"`; every briefing ends with that line, so it is the last thing written.
- **Reports written before the VERDICT convention looked like failures.** The production setup ran a cheap model pass that read the prose and appended the missing VERDICT line, then rescanned. Here: add the line by hand, or leave `verdict` unset for those nodes.
- **Two controllers both deployed.** An older hourly supervisor loop and its replacement cron job both ran for a night. Fix: one controller per DAG, a `flock` per tick, and markers checked before every launch.
- **The LLM detector failed and the DAG idled silently.** The production cycle asked a model "dispatch or not?" and defaulted to no on any error, so a rate limit meant an idle night. Fix: the scan here is deterministic; every failure path (`validate`, launch rc, watchdog) notifies.
- **A watchdog restarted a supervisor that had finished on purpose.** Fix: `STOP` sentinel; the tick exits early when it is present.
- **The session registry said 91 agents were "running" with no tmux session behind them (2026-10-18).** Fix: `running` asks tmux directly and checks the pane has a child process, never a status file.
- **A remote watcher hung for 13 days with both done-sentinels present (2026-10-29).** `ssh host 'ls DONE_*; pgrep -fc job'` failed once the job exited (`pgrep` returns 1), so the "retry later" branch fired forever. Fix: test sentinels in their own call, `|| true` after `pgrep`.
- **Agents forgot to report completion.** Fix (in `deploy_agent`): an EXIT trap posts "agent exited (code N)" on any exit; briefings carry the curl fallback above for non-MCP CLIs.

Not included: conditional edges chosen by an LLM. The production setup layered a cheap detector model plus a dispatcher model on top of this scan to pick between branches by VERDICT text. Add that as a step in `dag_cycle.sh` that reads `dag.py status` if you need it.
