# Routines: the briefing, and upkeep that notices when it stops

**What people see.** One message in the morning: what is open, what is stuck, what changed, what matters today. The stand-up is a part of it and not a second message. If a source is
out of date or a job did not run, it says so there.

**Why.** Every new tool needs somebody who notices when it breaks. Without that it fails silently, and a briefing built on old data looks as good as a true one.

**How it works.** `engine/routines.py` and one file, `routines.yaml` (example: `engine/routines.example.yaml`). When a routine is due, a message goes into the queue of its channel. So it has what each message has:
it survives a restart, is tried again, waits out a usage limit, shows Stop. Two things keep it cheap and honest:
- **A `check` runs first**, without AI. If it prints nothing, nobody is woken.
- **The receipt comes from the queue**, not from the agent. `python -m engine --routines` shows for each when it last ended well, whether it is late, and whose it is. It ends with 1 if one is late: call it from
  cron or launchd and report by another route, because a routine can't report that all routines have stopped.

**When you build something new**, answer three questions in the same piece of work: Who owns it? How does one see that it works? Which routine looks? Extend one that is there before you add another.

**What went wrong**
- *Two reports in the morning* that said half the same. Two routines in one channel at the same time are refused.
- *After an outage all missed briefings came at once.* Only the latest is made up for, within 6 hours; otherwise it is noted as missed.
- *The briefing was mixed into a job that was running.* A routine is always a run of its own.
- *A script that failed looked like "nothing new".* A check that ends with an error wakes the agent, and the error comes first.
- *It repaired too much.* Every routine is told: look and report. Deleting, writing to others and releasing need a yes each. That is an instruction, not a lock: what the agent must not be
  able to do belongs into `permissions` and into what its keys allow.

**Build your own.** A table with (name, due time) as its key, so that nothing runs twice, and your queue.

**On Slack.** The same. Slack's own reminders and workflows post texts, but they don't wake the agent.
