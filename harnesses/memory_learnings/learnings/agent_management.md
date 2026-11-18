# Agent management
> summary: Do/don't rules for deploying, watching and chaining subagents; watcher patterns.
> updated: 2026-11-09

## Don't
- **Don't assume a process crashed because its tmux pane is quiet.** Check the DB, output files or `ps` instead. tmux keeps ~2000 lines of scrollback by default; a 10-hour job scrolls its start off.
- **Don't report a process as running because its tmux session exists.** A session sitting at a shell prompt means the process already exited.
- **Don't nest agent CLI calls.** `subprocess.run(["claude", "--print", ...])` from inside a Claude agent hung forever. The agent is the LLM; do the work directly.
- **Don't let two agents edit the same file.** Split ownership by file or directory in the briefing.
- **Don't use `set -e` in watcher scripts.** Polling commands return non-zero for normal states (no session yet, no match) and the watcher dies silently. `set -u` at most.
- **Don't poll from inside the manager agent.** The loop already polls the bridge. A sleep loop inside the agent burns the invocation timeout and context.
- **Don't repeat an unchanged status report.** Say "no change since HH:MM".

## Do
- **Fire and forget.** Deploy, confirm the agent started, return to the user. Agents notify on exit.
- **Subagents get send-only Telegram.** They post progress; only the manager reads and answers the user.
- **Syntax-check before redeploying a fix:** `uv run python -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" script.py`.
- **Index the codebase before scaling out.** New agents read MODULE_INDEX / RESULTS_INDEX first instead of grepping at random.

## Watchers and chains
- **Two-phase watcher.** Wait for the predecessor session to *appear*, then wait for it to *finish*. Checking only for absence fires immediately when the predecessor hasn't started yet.
- **LAUNCHED markers for fan-in.** When C depends on A and B, A's and B's launchers `touch LAUNCHED_A` / `LAUNCHED_B`; C's watcher waits for both markers before checking completion.
- **Orphaned workers outlive their parent.** 29 joblib/loky workers (PPID 1, ~3 days old, ~4 GB RSS) were found after a parent crashed (2026-11-09). Sweep with `pgrep -af popen_loky_posix` and check PPID=1 before killing.
