# Channels and access

**What people see.** Each agent has its own channel. Whoever is listed for it just writes there, without a
command or a mention. Others get no answer.

**Why.** An agent with a shell obeys whoever can write to it. The channel is the front door, so the list of
people is the lock.

**How it works.** `ChatApp.people` maps a channel to the user IDs that may reach the agent. `allows()` checks
every message and every click before anything else sees it. A thread follows the rules of its channel.

**What went wrong**
- *A forgotten setting would have opened an agent to the whole server.* So an empty list means nobody, not everybody.
- *Buttons.* Everyone who sees a button can press it. Clicks need the same check as messages.
- *Names.* Display names can be changed by their owner. Check IDs only.
- *Bots.* Two agents that hear each other can answer forever. Ignore bots, except as in [Agents talking to each other](agents_talking.md).
- *File names.* The sender chooses them. Keep only the last part, and put the message ID in front.

**Build your own.** Read the list from a file that the agent cannot change. Test four cases: listed, not listed,
other channel, bot.

**On Slack.** Channel IDs start with C and user IDs with U. A person can invite an app to a channel, so check the
channel too. Socket Mode connects from the inside out, so no public address is needed; it takes an app-level token
(`xapp-`) besides the bot token. With several connections open, an event goes to any one of them: run one process per app.
