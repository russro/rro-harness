# tgwrap

**Problem.** Long jobs (training runs, evals, data pipelines, agent launches) finish or
crash while nobody is looking. Finding out hours later from a stale log costs a GPU-night.

**Pattern.** Wrap the command. The wrapper streams its output, keeps the last stderr lines,
and on exit sends one Telegram message: ✅/❌, exit code, duration, host, and the stderr
tail on failure. The exit code passes through, so it drops into scripts and `&&` chains.
For a job that is already running, watch its PID instead.

```
tgwrap --notify-start --label sweep-a -- uv run train.py --cfg a.yaml
  🚀 [sweep-a] started            host: gpu-node-1
  ❌ [sweep-a] uv run train.py --cfg a.yaml exited 1 (2h 14m 3s)
     host: gpu-node-1
     Last lines:
     torch.OutOfMemoryError: CUDA out of memory ...
```

## Files
| File | Purpose |
|---|---|
| `tgwrap.py` | run mode and PID-watch mode |
| `tgwrap` | bash shim for PATH; keeps your cwd, uses the repo's uv env |

## Setup
```bash
ln -s ~/projects/rro-harness/harnesses/tgwrap/tgwrap ~/.local/bin/tgwrap
```
Target, first match wins: `$TGWRAP_BRIDGE_URL`, `$TELEGRAM_BRIDGE_URL`, then
`http://127.0.0.1:<bridge.port>` from config, with `BRIDGE_TOKEN` from `.env`. If the bridge POST fails it tries the Bot
API directly with `$TELEGRAM_TOKEN` + `$TELEGRAM_CHAT_ID` (useful on GPU nodes with no
bridge but outbound HTTPS). If both fail it prints `NOTIFICATION NOT DELIVERED` on stderr.

```bash
tgwrap --label eval -- bash run_eval.sh             # ping on exit
tgwrap --notify-start --every 3600 -- make data     # plus start + hourly "still running"
tmux new-session -d -s train-a "tgwrap --notify-start --label train-a -- uv run train.py"

# already running, no wrapper:
tgwrap --pid 41234 --label train-a --log logs/train.log
tgwrap --pid 41234 --ssh user@gpu-node-1 --label remote-train
# if the job writes its own exit code, the ping reports it:
nohup bash -c 'python job.py; echo $? > job.rc' &  tgwrap --pid $! --rc-file job.rc
```

## Prompt snippets
In every subagent and supervisor briefing that launches jobs:
```
Wrap long or background jobs so you get an exit ping:
  uv run python <repo>/harnesses/tgwrap/tgwrap.py --label <name> -- <cmd>
Already running without it? Watch the PID:
  tgwrap.py --pid <PID> --label <name> [--ssh user@host] [--rc-file F]
```

## Failure modes
- **No ping because the env var was missing (2026-07-21).** An agent wrapped three runs in
  the old tgwrap, but its shell lacked the bridge URL variable, so notifications were
  disabled with one WARNING line at startup that nobody saw. Three runs finished
  unannounced. Fix: the bridge URL falls back to the config's bridge port, so there is
  always a target; an undeliverable ping prints a loud stderr line instead of a warning.
- **The PID watcher reported its own exit code.** The old recipe for unwrapped jobs was
  `tgwrap -- bash -c 'while kill -0 PID; do sleep 30; done'`, which always reported
  "exited 0": the watcher's code, not the job's. Fix: `--pid` mode says "exit code unknown"
  (❔) unless `--rc-file` gives it the real one.
- **A remote watcher hung for 13 days (2026-10-29).** It ran `ssh host 'ls DONE_*; pgrep -fc ...'`.
  Once the job ended, `pgrep` returned 1, the ssh call "failed", and the retry branch looped
  forever with both DONE sentinels present. Fix: `--ssh` mode runs
  `kill -0 PID && echo ALIVE || echo GONE` and only trusts those two words; anything else
  (ssh down) is "unknown", and after 10 unknown polls you get a warning instead of silence.
- **Zombies look alive** (design note). `kill -0` succeeds on a zombie (exited, not yet
  reaped), so a naive watcher of its own child never ends. Here: local `--pid` checks
  `/proc/<pid>/stat` and treats state `Z` as gone.
- **Signal deaths** (design note). Python reports them as negative codes; they are mapped to the shell convention 128+n
  (SIGTERM → 143). SIGINT/SIGTERM/SIGHUP to the wrapper are forwarded to the child, so
  `tmux kill-session` still produces an exit ping.
