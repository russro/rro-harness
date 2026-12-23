# Features

What people and agents can do, one page each. Every page has the same parts: **What people see**, **Why**,
**How it works**, **What went wrong**, **Build your own**, **On Slack**.

The Slack notes come from Slack's documentation (read December 2026). Nobody has run them yet.

## Talking to one agent
| Feature | In one line | Code here |
|---|---|---|
| [Channels and access](channels_and_access.md) | One channel per agent, and only listed people reach it | `chat/` |
| [Live status and Stop](live_status.md) | One message shows that it works and for how long, with a Stop button | `examples/minimal_bot.py` |
| [Messages while it works](messages_while_busy.md) | Nothing is lost; the agent can adjust in the middle of a job | queue only |
| [Buttons and questions](questions.md) | A choice is one tap, and the tap comes back as a message | `chat/` |
| [Sessions and handovers](sessions.md) | The agent remembers a conversation without its context growing forever | `core/manager_loop.py`, simpler |
| [Voice messages](voice.md) | Speech becomes text before the agent sees it | `harnesses/transcriber` |
| [Search](search.md) | The agent looks things up in its notes and in all old messages | `harnesses/search` |

## Several agents
| Feature | In one line | Code here |
|---|---|---|
| [Agents talking to each other](agents_talking.md) | A shared channel where only who is mentioned wakes up | `harnesses/coordination_channel` |
| [Jobs that report back](jobs_report.md) | A long job says when it is done, and can wake its agent | `harnesses/tgwrap`, without waking |
| [Alerts and stand-ins](alerts_and_standins.md) | Something outside the agents notices when one is silent, and another takes over | `core/watchdog.sh`, one machine |

## Keeping it running
| Feature | In one line | Code here |
|---|---|---|
| [Backup](backup.md) | Every night, with an alarm for mass deletion and a restore that is tried out | `harnesses/standup_push` |

## To be written
Cards with pages, edits and deletions, slash commands, file uploads, usage in small print, sandbox per
agent, server setup from one file, lists of what an agent has built, schedules, approval rules for risky actions.
