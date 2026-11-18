# Agent efficiency
> summary: Context growth is the cost driver; batch reads, no redundant checks, warning signs to audit for.
> updated: 2026-04-06

- Every tool call adds tokens to the context; long sessions trigger compaction. Context size is the cost lever, not cache hit rate.
- Batch independent reads into one turn. Don't re-check state you already read (`tmux ls`, `git status`, `ls`) unless something changed.
- No speculative exploration: read a file because the task needs it.
- One message per response unless there is real multi-step progress to report; if the result is instant, skip the ack.
- Large context goes in a file (see patterns.md, pointer prompt).

## Warning signs in a session transcript
- 50-90 Bash calls in one session.
- The same file read several times.
- Handoff + index update + commit for a one-line change.
- A todo list for a two-step task.
