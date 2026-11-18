# Deploy agent

**Problem.** The manager hands work to subagents and has to get back to the user right
away. Subagents launched ad hoc kept missing the house rules (RAM caps, no `/tmp`, commit
discipline, how to report), went silent when they finished or crashed, and collided on
session names.

**Pattern.** One script launches every subagent. It renders a briefing that carries the
task *plus* the operational rules, starts the agent CLI in its own tmux session with a
short pointer prompt, and installs an EXIT trap that pings Telegram with the exit code.
The manager confirms the launch and moves on. It never polls.

```
deploy_agent.sh deploy my-project dev @task.md
  ├─ name     agt-my-project-dev-<n>      (n = 1 + max over live tmux AND past state dirs)
  ├─ state/sessions/<name>/TASK_BRIEFING.md   ← briefing_template.md + task + config values
  ├─ run.sh   export RROH_AGENT_NAME=<name>; trap ping EXIT; [mem_guard run --] <backend cmd>
  └─ tmux new-session; pipe-pane → output.log; send-keys "bash run.sh"
        agent: 🚀 start ping … works, pings milestones … writes changelog
        trap:  ✅/❌ "[dev — my-project] agent exited 3 (12m 4s)" + output tail
```

## Files
| File | Purpose |
|---|---|
| `deploy_agent.sh` | `deploy`, `continue`, `status` subcommands |
| `deploy_lib.py` | session naming, backend command rendering (shell-safe), briefing rendering |
| `briefing_template.md` | the injected rules; `${placeholders}` filled from config |

## Setup
Config: `deploy` section (`session_prefix`, `projects_root`, `default_backend`,
`default_model`, `briefing_template`, `notify_start`, `exit_tail_lines`, `launch_prefix`,
`scratch_root`, `max_cpu_workers`, `git_push_timeout_s`) and `backends.<name>.first|continue`.
Also reads `bridge.port` and `mem_guard.per_agent_max` for the briefing.

```bash
H=harnesses/deploy_agent/deploy_agent.sh
bash $H deploy my-project dev "Add a --dry-run flag to scripts/sync.py, with tests"
bash $H deploy my-project rev @briefings/review_task.md --backend codex --model gpt-5
bash $H status                                  # running / idle / gone + last exit code
bash $H continue agt-my-project-dev-1 "Also update the README"   # only when idle
```

`launch_prefix: ""` wraps the agent in `harnesses/mem_guard` (RAM cap) when that module is
present; `"none"` runs it bare. Each agent gets `RROH_AGENT_NAME=<session>` exported, which
`harnesses/gpu_lease` uses as the lease holder.

Other CLIs: add a `backends.<name>` entry with `first` and `continue` templates. Keep
`{prompt}` as its own shell word; the renderer quotes each word, so a prompt with quotes,
`$` or newlines stays one argument. (Inside a `bash -c '... {prompt}'` string it would be
re-parsed by the inner shell. Don't do that.)

## Prompt snippets

The launch prompt is only a pointer:
```
Read your task briefing at <state>/sessions/<name>/TASK_BRIEFING.md and carry out every
deliverable in it. Follow its operational rules. When done, write the changelog it asks for.
```

The injected rules are in `briefing_template.md`. The parts that changed behaviour most:
```
You are a fire-and-forget agent. Nobody polls you. The manager learns what you did
from your Telegram messages and your changelog, nothing else.
```
```
Other agents share this worktree. Stage by explicit path; never `git add -A`,
`git add .` or `git commit -a`. Leave files you did not touch alone.
```
```
If you spawn sub-agents: copy this whole "Operational rules" section into their
briefings, including this paragraph.
```
Manager-side nudge (in `manager.nudges`):
```
Subagents are fire-and-forget: deploy, confirm, move on. Never poll.
```

## Failure modes
- **Long inline prompts lost most of the task.** A 14 KB inline prompt got 1 of 14 tasks
  done; the same content as a file behind a ~400-byte pointer got 10 of 10. Fix: the
  briefing is always a file and the CLI only gets the pointer.
- **Agents went silent on exit.** Completion messages depend on the agent remembering to
  send them; an agent that crashes or dies on a rate limit sends nothing. Fix: the EXIT
  trap in `run.sh` pings on every exit, including `tmux kill-session` (SIGHUP), with the
  exit code and, on failure, the output tail.
- **Session-name collisions after a kill.** Counting only live tmux sessions reissued the
  name of a session killed during a backend switch, whose state dir still existed. Fix:
  the next number is computed over live sessions *and* past state dirs.
- **A lingering tmux session counted as a running agent.** After the agent exits, the shell
  stays, so the session looks alive. A wave scheduler counting sessions pinned its capacity
  gate at the high-water mark and starved its queue. Fix: `status` (and anything that
  counts) treats a pane as running only if its shell has a child process.
- **Host OOM hang (2026-09-30).** Agent jobs exhausted RAM on a 124 GB box shared with
  other work and the machine hung. Fix: per-agent cap (48 GB, 90 GB total for all agents)
  via `launch_prefix` / `mem_guard`, plus the briefing rules: check `free -g` before
  >8 GB jobs, at most 4 CPU workers, kill your background jobs before exiting.
- **Shared worktrees.** Several agents work in one repo at once, so `git add -A` commits
  other agents' half-done files. Rule: own files only, stage by explicit path.
- **`git push` can hang in a non-interactive agent session** (credential prompt, network).
  Rule: `timeout 30 git push`.
- **`/tmp` is wiped on reboot and not backed up.** Rule: the briefing says where scratch
  and referenced outputs go instead.
- **`uv run` on a GPU node re-synced the lockfile and replaced the pinned torch build**,
  breaking vLLM. Rule: on nodes with a pinned stack, use `.venv/bin/python`.
- **Subagents and the user's inbox.** Only the manager reads and answers user messages;
  subagents are told their Telegram access is send-only so two agents never handle the
  same message.
- **`--continue` resumed the wrong conversation.** Claude's `--continue` picks the most
  recent conversation in the working directory, so with two agents in one repo the
  follow-up can land in the other one. The source system stored each agent's session ID at
  exit and used `--resume <id>`. **Stub here:** `continue` uses the generic template; the
  session-ID capture is CLI-specific and not implemented. Until then, give agents that need
  follow-ups their own working directory (e.g. a git worktree).
- **Typing into a busy pane** (design note). Keys sent while the agent runs go to its stdin
  or sit in the tty buffer. So `continue` refuses unless the pane is idle (`--force` to
  override).
