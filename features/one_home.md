# One place where an agent works

**What people see.** Whoever asks an agent something, and wherever: its steps, its status message and the Stop button show in the
agent's own channel. A small line says who asked what. Only the answer goes to where the question was. Its person can write in the
agent's channel to correct it, also while it works on somebody else's request.

**Why.** An agent that listens in several places (its own channel, the one shared with other agents, a second app) used to show its work
wherever the last message came from. Its person looked at a silent channel, thought it was down, and what they wrote there waited.

**How it works.** Three separate things, which are easy to mix up:
- **Where it was asked.** The answer goes there.
- **Its home.** One channel per agent. Status, steps and Stop are there, always.
- **What it hears while it works.** Everything from its home, and from shared channels only what mentions it. A message from its person
  is acknowledged; one from another agent is taken in without a word, and can't approve anything.

`MinimalBot(home=...)` in `examples/minimal_bot.py` does the first two. The third needs an agent CLI that takes input during a run
([Messages while it works](messages_while_busy.md)).

**What went wrong**
- *Work started by a script* (a job that ended, a schedule) showed in whichever app the script's message reached first. A message that
  wakes the agent belongs in its home.
- *Two agents shared one settings file*, and the second one took the first one's channel for its home. Give each its own setting, and test it with both.

**Watch out for:** the answer must not go home as well, or the one who asked waits for ever. Keep "asked at" and "shown at" in two variables.

**Build your own.** One setting, `home`, and one `if` where the status message is sent. Do it as soon as an agent listens in a second place.

**On Slack.** The home is a channel with the person, the agent and nobody else. The app must be a member of each channel it should hear.
In a shared channel, answer in the thread of the question.
