# The engine

**Problem.** `examples/minimal_bot.py` shows the idea, but it keeps its queue in memory, has one worker for all channels, and continues
"the latest" conversation. That is not enough for something people rely on.

**Pattern.** One process. Every channel has a worker, an agent and a session of its own. All state is in one SQLite file.
It knows neither the chat app nor the agent: it uses `ChatApp` (`chat/base.py`) and `Agent` (`agents/base.py`) and looks at what they can do.

```
chat app ──event──▶ inbox (queued) ──▶ worker of the channel ──▶ agent, in exactly this channel's session
   ▲                                          │  new messages during the run: steer, or next turn
   └── outbox ◀── one transaction: messages done + session + answer ◀──┘
```

## Start
```bash
uv sync --extra slack                 # or discord
cp config.example.yaml config.yaml    # section "engine": channels and people, agent, permissions
uv run python -m engine --check       # says what is missing, starts nothing
uv run python -m engine
```
Slack's app settings are at the top of `chat/slack_app.py`. In the chat: **stop** (or the button), **!new**, **!help**. `--status` shows the
queue and ends with 1 if the engine gave no sign of life for 2 minutes, `--routines` ends with 1 if a routine is late: call both from cron or launchd and report by another route.

To build on it from your own program: `Engine(chat, make_agent, Store(path), Settings(...))`, see the top of `engine.py`.

## Files
| File | Purpose |
|---|---|
| `store.py` | The SQLite file: inbox, runs, outbox, questions, sessions, handovers, limits, bookmarks |
| `engine.py` | `Engine` sorts what comes in, `Lane` is the worker of a channel. `Settings` has every number |
| `prompts.py` | What the agent is told, the handover, and the block with which it sends files and asks questions |
| `routines.py` | What comes back at set times, its receipts, and sources that can go stale. Example: `routines.example.yaml` |
| `__main__.py` | The program: reads `config.yaml` |

## What people can do
- **Answers stay where the question was**, in the channel or in its thread. In a thread the agent is told what the thread is about. Only what is private goes out as a direct message,
  and if that can't be delivered the channel gets a note without the content.
- **Stop** is on the status message, which stands where the question was: in the channel for a question in the channel. It ends that run and nothing else.
- **Cancel** is on each message that has to wait longer than `queued_after`. It takes back that one. If the work has begun by then, it says so.
- **Voice** (`voice: true`): a recording is turned into text once and kept with the message, so a second try and the next session know it. "Stop" can be said. Both buttons work as for text.
- **To-dos**: "remind me to ..." is written down and confirmed by the program, not by the agent: `features/commitments.md`.
- **Routines**: a briefing, and upkeep with owners and receipts: `features/routines.md`.

## What is guaranteed
- **Late, not lost.** A message is stored before anything else happens. The run, its messages, the session and the answer are settled in one
  transaction. The answer waits in `outbox` until the app has taken it, so a chat app that is down costs no second run.
- **What can happen twice:** a piece of an answer, if the crash falls between the app taking it and us noting that. And what the agent did before a
  crash in the middle of a job: the next run is told so and looks first. Nobody can promise "exactly once" for work in the real world.
- **One engine per file.** A second one refuses to start.

## When something goes wrong
| What | What happens | Limits |
|---|---|---|
| The engine is killed | At the next start the agent that was left is ended (checked by PID *and* start time), its messages go back | counts as a try |
| The engine is ended properly (SIGTERM) | The agent and all it has started end, messages go back | costs no try |
| A run fails | A new session tries again after 1, 2, 4 ... 30 minutes. A new message tries at once | 3 tries for each message, then it says so |
| Usage limit, missing login | Everything with this provider waits, for the reset if the agent names it, else 15 to 60 minutes. Session and messages stay | costs no try, one line per channel |
| A run takes too long | It is ended and the person is told. No second try: it would take as long again | `timeout_s` |
| The chat app is gone | Answers wait and are tried again after 5 s to 5 min | 2 days |
| The app refuses a message | Not tried again; the person gets one line, the text stays in `outbox` | |

## Sessions
A session ends when it is **quiet** (55 minutes), **big** (120,000 tokens, or 60% of the window; for agents that don't say, 25 runs), **asked** (`!new`), when
the **rules** (instructions, model) changed, or when a run **failed**. Except after a failure the old session writes the handover, with fixed parts (Wanted, State, Open,
Running, Learned, Where). It is kept only if it has the `SUMMARY:` line, so an apology is never taken for one. The next session gets the
instructions, the handover, the last 30 messages and the new ones.

## What an agent can do decides
| `Capabilities` | With it | Without it |
|---|---|---|
| `sessions` | Goes on with exactly the session stored for the channel | Every run starts fresh with the last messages. Never "the latest session in this folder" |
| `steer` | A message during a run reaches it; done only if it confirms having read it | It is the next turn |
| `models` | The router may choose | The router's choice is only written down |
| `context_size` | Sessions end by tokens | Sessions end by the number of runs |
| `limit_reset` | Waits until the time named | Waits longer each time |

`ClaudeAgent` has all of them, `CodexAgent` has sessions and models, `CommandAgent` has sessions if its entry in `backends:` has `resume` and `session_pattern`.

## Permissions
- Nobody listed for a channel means nobody. Clicks are checked like messages.
- The agent starts in the strictest mode that works without a person at the terminal: what isn't allowed is refused. Loosen it with `permissions` or `args`, on purpose.
- It sees `PATH`, `HOME` and the like, not the bot's tokens. What it needs besides, such as an API key, is named in `env`.
- Files go out only with `send_files: true`, only from the channel's own folder, and never with something in them that looks like a key (`chat/outgoing.py`).
- Slack opens no previews of links the agent writes, and its `<!channel>` calls nobody.
- **What this does not do:** agents that run under one account can read each other's files, and an agent with a shell can go round every check above. Separation needs separate
  accounts, containers or a sandbox: `features/sandbox.md`.

## The model router
Off means off. `observe` (the default) writes what it would choose into `runs.suggested` and changes nothing. Look at that before you set it to `on`:
```sql
SELECT suggested, count(*), avg(tokens), sum(state='failed') FROM runs WHERE suggested IS NOT NULL GROUP BY suggested;
```

## Failure modes
- **The status with its Stop button stayed after a crash.** Its place is stored with the run and it is removed at the next start; until then a click on it removes it.
- **One outage was announced twice.** A run that had begun before the limit ended well and lifted the hold. Only runs that began after it count now.
- **A new session knew nothing.** A limit had ended it before it began, and it was "continued" without its instructions. Such a session is not kept.
- **The answer never came.** A server that the agent had started held the output open. Two seconds after the agent has ended nobody waits for more.
- **Stop left something running.** A child ignored SIGTERM and outlived the agent. And background jobs of finished commands were in no group of the agent. `Tree` looks for all of them and waits until they are gone.
