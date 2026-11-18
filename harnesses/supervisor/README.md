# Supervisor

**Problem.** Multi-day work (an experiment queue, a data collection across GPU nodes, a
review pass) needs someone to check progress, start the next step and commit results
every half hour, including overnight. A single long-running agent session drifts, bloats
its context, and dies silently.

**Pattern.** Cron starts a fresh, short agent session ("tick") on a fixed cadence. The
tick reads its goals, its own state file and a note about the last tick, does one round
of work (usually deploying workers through `deploy_agent.sh`), rewrites the state file,
and exits. A bash wrapper handles everything that must not depend on the model:
locking, the usage gate, the timeout, recording the last tick, and failure pings.

```
cron */30 ─► supervisor.sh <name>
              ├─ flock state/supervisor/<name>/lock   (busy → skip)
              ├─ state.md starts with DONE → remove cron line, 🏁 ping, exit
              ├─ harnesses/usage_gate/usage_gate.sh   (exit 1 → skip)
              ├─ prompt.md = prompt_file + state.md + last_tick.md + tick rules
              ├─ timeout <timeout_min>m <backend> "Read prompt.md and run one tick"
              │     tick: check, commit, deploy workers, 1-3 line Telegram, rewrite state.md
              ├─ last_tick.md ← rc, duration, output tail   (read by the next tick)
              └─ ❌ / ⚠️ timeout ping   (success stays quiet; the tick reports itself)
```

## Files
| File | Purpose |
|---|---|
| `supervisor.sh` | one tick: lock, DONE, gate, prompt, run, record, notify |
| `supe.py` | loop config, prompt assembly, tick counter, last-tick record |
| `supervisor_prompt.example.md` | goals / stop condition / per-tick rules / state format |

## Setup
Config: `supervisor.defaults` and `supervisor.loops.<name>` (`workdir`, `prompt_file`,
optional `state_file`, plus any default overridden per loop: `backend`, `model`,
`timeout_min`, `usage_gate`, `notify_on_success`, `remove_cron_on_done`, `last_tick_lines`).

```bash
cp harnesses/supervisor/supervisor_prompt.example.md data/supervisors/my_project.md  # edit it
# config.yaml → supervisor.loops.my_project: {workdir: ~/projects/my-project,
#                                             prompt_file: data/supervisors/my_project.md}
bash harnesses/supervisor/supervisor.sh my_project      # one tick by hand first
crontab -e
#   PATH=<your-home>/.local/bin:/usr/local/bin:/usr/bin:/bin
#   */30 * * * * cd ~/projects/rro-harness && bash harnesses/supervisor/supervisor.sh my_project >> logs/supervisor_cron.log 2>&1
```
Each tick runs with `RROH_AGENT_NAME=supe-<name>` (GPU lease holder name). Tick logs:
`state/supervisor/<name>/tick_NNNNN.log`, last 50 kept.

To change course mid-run, edit the prompt file **and** append the change to the state
file (see failure modes). To stop: write `DONE` (exactly, alone) as the state file's first line, or remove
the cron line.

## Prompt snippets
Appended by `supe.py` to every tick prompt:
```
- Hard limit: 50 min, then you are killed. Do one tick of work and exit.
  Never sleep or poll waiting for something; the next tick checks again.
- Before exiting, overwrite <state file> (under 60 lines): current status, what is running
  and where, decisions, and a "Next" list. Put DONE on the first line only when the stop
  condition in your instructions is met; that ends the loop.
```
From the example prompt:
```
A null result is not a reason to stop.
Never call the agent CLI from inside this session: nested CLI calls hang.
Send one Telegram message, 1-3 lines, only if something changed. No message for a quiet tick.
```

## Failure modes
- **A prompt change didn't reach the running tick (2026-10-08).** A loop's prompt was
  switched to explore mode ("a null result is not an exit") at 00:47. The tick started at
  00:00 was still running on the old prompt, wrote DONE at 01:40, and the next cron fire
  saw DONE and removed itself, so nothing ran overnight. Fix: ticks are capped
  (`timeout_min`) and forbidden to wait, so a change lands within one cadence; state
  changes go into the state file, which every tick re-reads; after changing exit
  semantics, check that the next tick actually launched.
- **"Previous tick still running" checks that lied.** The source loops checked for a live
  tick with `tmux has-session` + `pgrep`. A session whose agent exited still has a shell,
  and `pgrep -f <pattern>` can match the checking shell's own command line. Fix: `flock`
  on a per-loop lock file. The kernel drops it when the tick process dies, so no stale
  locks; the lock fd is closed for the agent (`9>&-`) so a tmux server or worker the tick
  starts can't inherit and hold it.
- **`set -e` in watcher scripts exited silently** when a poll returned non-zero for a
  valid state. Fix: `set -u` only.
- **A remote check looped for 13 days (2026-10-29)** because `pgrep` returning 1 made the
  whole ssh call look failed. Tell "not running" apart from "couldn't check"; see
  `harnesses/tgwrap` (`--pid --ssh`).
- **Nested CLI calls deadlock.** An agent that shells out to `claude --print` from inside
  its own session hangs forever. Ticks deploy workers into tmux with `deploy_agent.sh`
  and return.
- **Usage burn.** At one point 15 supervisor loops shared one plan's 5-hour and 7-day
  limits. Fix (2026-11-09): every tick passes `harnesses/usage_gate` first; it skips
  (exit 1) above the configured percentage and pings once when it flips, with per-loop
  caps so low-priority loops pause first.
- **Silent tick failures.** Fix: the wrapper pings on non-zero exit and on timeout
  (rc 124) with the log path; success stays quiet because the tick sends its own report.
- **State files grow.** Ticks that append notes every round turn the state file into the
  bulk of the prompt (one loop's state reached a dozen multi-line lanes plus a page of
  notes, and was archived by date dozens of times). Fix: the tick overwrites it, under
  60 lines, with a fixed outline.
