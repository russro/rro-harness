# Features

What people and agents can do, one page each. Every page has the same parts: **What people see**, **Why**,
**How it works**, **What went wrong**, **Build your own**, **On Slack**.

The Slack notes come from Slack's documentation (read December 2026). `chat/slack_app.py` follows them, but nobody has run it against a real workspace yet.

## Talking to one agent
| Feature | In one line | Code here |
|---|---|---|
| [Channels and access](channels_and_access.md) | One channel per agent, and only listed people reach it | `chat/` |
| [Live status and Stop](live_status.md) | One message shows that it works and for how long, with a Stop button | `examples/minimal_bot.py` |
| [One place where it works](one_home.md) | Steps and Stop show in the agent's own channel, wherever it was asked | `examples/minimal_bot.py` |
| [Messages while it works](messages_while_busy.md) | Nothing is lost; the agent can adjust in the middle of a job | `engine/` |
| [Buttons and questions](questions.md) | A choice is one tap, and the tap comes back as a message | `engine/`, `chat/` |
| [Cards with pages](cards.md) | A long report is one message; many questions are answered at once | page only |
| [Edits and deletions](edits_deletions.md) | The agent goes by the corrected text | `engine/`, on Slack |
| [Slash commands](slash_commands.md) | `/new`, `/stop` and `/help` work also when the agent is busy | `engine/`, as words |
| [Files in and out](files.md) | Drop a file into the chat, get files back | `chat/` |
| [Sessions and handovers](sessions.md) | The agent remembers a conversation without its context growing forever | `engine/` |
| [Voice messages](voice.md) | Speech becomes text before the agent sees it | `harnesses/transcriber`, `engine/` |
| [A to-do list that is kept](commitments.md) | "Remind me to ..." is saved, confirmed by the program, and in the next briefing | `engine/` |
| [Search](search.md) | The agent looks things up in its notes and in all old messages | `harnesses/search` |

## Several agents
| Feature | In one line | Code here |
|---|---|---|
| [Agents talking to each other](agents_talking.md) | A shared channel where only who is mentioned wakes up | `harnesses/coordination_channel` |
| [Jobs that report back](jobs_report.md) | A long job says when it is done, and can wake its agent | `harnesses/tgwrap`, without waking |
| [Goals for recurring jobs](goals.md) | A job that recurs has goals and dates, and at the end somebody asks whether to stop it | `harnesses/goals` |
| [Routines](routines.md) | One briefing with the stand-up in it, and upkeep with owners, receipts and stale sources | `engine/` |
| [Schedules](schedules.md) | An agent can plan its own jobs, inside its sandbox | page only |
| [What an agent has built](feature_list.md) | A list in every new session, so nothing is built twice | page only |
| [Asking before risky actions](approvals.md) | What it just does, what it asks, what needs a yes of its own | page only |
| [Alerts and stand-ins](alerts_and_standins.md) | Something outside the agents notices when one is silent, and another takes over | `core/watchdog.sh`, one machine |

## Keeping it running
| Feature | In one line | Code here |
|---|---|---|
| [Backup](backup.md) | Every night, with an alarm for mass deletion and a restore that is tried out | `harnesses/standup_push` |
| [When the plan is used up](limits.md) | Agents wait for the reset and go on; background work makes room before that | `engine/`; `harnesses/usage_gate` for making room |
| [A second app as the spare](spare_app.md) | If the chat app is down, the agents can be reached in another one | `chat/spare.py` |
| [Usage in small print](usage_small_print.md) | Everybody sees their part of a shared plan | page only |
| [Which model answers](model_router.md) | Small things to a small model, with a log to learn from | `harnesses/model_router` |
| [A sandbox for each agent](sandbox.md) | One person's agent can't reach another's files | page only |
| [The server from one file](server_setup.md) | A new person has a channel and an agent in a minute | page only |
