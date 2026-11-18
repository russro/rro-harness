# Infrastructure
> summary: Shell, tmux, git and process gotchas that each cost at least an hour once.
> updated: 2026-10-08

## Shell
- **`set -a` when sourcing .env.** Without it the variables are set but not exported, so child processes (the agent CLI, curl wrappers) don't see them.
- **`pkill -f <pattern>` kills its own wrapper.** Inside `bash -c "..."` or `ssh host "..."` the wrapper's command line contains the pattern too (exit 144/255). Kill by PID, or use `pkill -f "patter[n]"`.

## git
- **`git push` hangs in agent sessions.** The credential helper waits for a TTY that never comes, even when the push went through. Always `timeout 30 git push ...`.
- **Old git lacks `merge-tree --write-tree`** (needs >= 2.38). On 2.34 it prints usage and exits non-zero, so `&& echo CLEAN || echo CONFLICT` reports a false conflict. Check `git --version` before trusting such a probe.
- **Read-only audits on repos with live agents:** `GIT_OPTIONAL_LOCKS=0 git status` so the audit doesn't take the index lock.

## Data moves
- **Log size and file count before and after every migration**, and before deleting the source (`du -s --apparent-size`, `find -type f | wc -l`). A cache migration on 2026-10-05 could not be verified afterwards because the source was already gone and nothing was recorded.

## Restarts
- **Restart via sentinel, not kill.** The agent touches `<state_dir>/restart`; the loop sees it and re-execs. An agent killing its own tmux session or loop takes itself down mid-turn.
- **Restart the bridge after editing it.** Python doesn't reload; the old code keeps running until restart.
