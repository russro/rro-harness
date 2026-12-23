# Goals

**Problem.** Recurring agent jobs (reviews, sweeps, check-ins) go on long after they have done what they were for, and goals set in a chat are forgotten.

**Pattern.** A table of goals with dates, and a script without AI that reads it on a schedule and wakes the agent only for a reason. The idea and the mistakes behind it: [features/goals.md](../../features/goals.md).

## Files
| File | Purpose |
|---|---|
| `goals.py` | Reads the table, decides, writes the message, hands it to a command. Standard library only |

## Setup
The table is described at the top of `goals.py`. Look at the message first, nothing is sent without `--to`:

```bash
python3 harnesses/goals/goals.py ~/my-workspace/goals.md
```

`--to` names a command that gets the message as its input and wakes the agent. With the bridge of this repository, `wake.sh`:

```bash
#!/usr/bin/env bash
source ~/rro-harness/core/lib.sh
rroh_send "$(cat)" "" "" 1
```

and in cron, every four hours: `30 2-22/4 * * * python3 ~/rro-harness/harnesses/goals/goals.py ~/my-workspace/goals.md --to "bash $HOME/wake.sh"`

While the plan is nearly used up, let [usage_gate](../usage_gate/README.md) hold it back: `usage_gate.sh --pct 60 && python3 ...`.

## Prompt snippets
```
A new recurring job that works towards something gets a row in goals.md: what can be checked, a date, and who checks it.
Set a goal to "done" only after you have looked. Only your person can drop one.
When a track has no open goal left, tell your person what came out of it and ask whether to stop the job.
Then stop it, or write the next goal, and move the finished rows below "## Closed".
```

## Failure modes
- **A broken row passes for "nothing to do".** An unreadable row, a missing date or a missing table wakes the agent to repair it.
- **The job list fails and looks like "no jobs".** A failing `--jobs` command is reported as such.
- **The bridge is restarting.** The command is tried four times within a minute and a half; then the script ends with 1.
