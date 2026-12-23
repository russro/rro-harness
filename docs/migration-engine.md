# From `074634e` to the engine

Nothing has to change: `examples/minimal_bot.py`, `core/` and your own `ChatApp` and `Agent` classes go on as before. What behaves differently even so:

| Where | Before | Now |
|---|---|---|
| `CommandAgent.stop()`, and `/stop` and time limits in `core/` | SIGTERM to the group | Ends everything the run has started, also background jobs of shells that are gone. SIGKILL after 3 s, takes up to 8 s. What was cut loose (tmux, `setsid -f`) lives on |
| The agent's environment | As given | Also has `RRO_RUN`, the mark by which its processes are found |
| `CommandAgent` cancelled from outside | The process lived on | It is ended |
| `SlackChat.max_len` | 3000 | 11500 |
| `SlackChat` text | `mrkdwn` | The `markdown` block; the old one if Slack refuses it. If you turned Markdown into `mrkdwn` yourself, stop doing so |
| `SlackChat` incoming text | As Slack sends it | `&amp;` and `<https://...\|label>` turned back into what was typed |
| `SlackChat` links | With previews | Without |
| `SlackChat`, the same event twice | Passed on twice | Passed on once |
| `SlackChat`, `ratelimited` | `ChatError` | Waits up to twice, then `Unreachable`. Edits and reactions don't wait |
| `split_text` | Cut code blocks open | Closes and opens them again |

New and optional: `ChatApp.changes` (then your handler also gets `Edited` and `Deleted`), `ChatApp.bookmarks` (then Slack fetches what was missed),
`Message.sent` and `Message.late`, `Agent.work()`, `Agent.steer()`, `Agent.can`.

## Taking single parts into a bot of your own
Each works without the engine:

| You want | Take | Needs |
|---|---|---|
| Ending an agent with everything it started | `Tree` in `agents/process.py` | nothing |
| Exact sessions, steering, limits by event | `agents/base.py`, `agents/stream.py` | `agents/process.py` |
| Fetching what was missed | `SlackChat.catch_up` and `_catch_up` | five small functions: `Bookmarks` in `chat/base.py` |
| Markdown with a way back | `SlackChat._show`, `_blocks`, and `split_text` | nothing |
| Queue, outbox, limits | `engine/store.py` | the data classes in `chat/base.py` |
| Handover | `HANDOVER` and `Handover` in `engine/prompts.py` | nothing |
| A check on outgoing files | `chat/outgoing.py` | nothing |

If you have a queue already, compare three things with it: is the answer stored in the same transaction that marks the messages as done; is a
message that was passed to a running agent marked as done only after the agent confirmed it; does a usage limit leave the count of tries alone.

## From `minimal_bot.py` to the engine
Its queue was in memory, so there is nothing to carry over. Fill in the section `engine` of `config.yaml` and run `python -m engine --check`. The agent
is stricter than before: `minimal_bot.py` ran it without any permission checks.
The database has a format number. A later version that changes it will say how to move; this one starts at 1.

## If you took `end_group` from `9f3aff6`
It ends one process group, and that is not everything: Claude Code gives each shell command a session of its own, so background jobs of commands
that were over lived on after a Stop. Use `Tree` from the same file instead; its top shows how. `end_group` is still there, for a single group.
