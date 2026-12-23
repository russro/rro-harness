# Schedules an agent can set itself

**What people see.** "Every Monday at eight, tell me what is new" works, and they can ask what is planned.

**Why.** An agent in a sandbox has no cron, and one outside it shouldn't edit everybody's.

**How it works.** `schedule.txt` in the agent's folder, one line per job in cron's form. A line runs a command, or wakes the agent with a text. The loop reads the file once a minute and runs
the jobs inside the sandbox. A command `schedule` checks the file and shows the next times.

**What went wrong**
- *Time zones.* The machine's, the person's and daylight saving time. Let a line name its zone, and show the next time in words.
- *The text for the later session was too short.* It knows nothing of today's talk. "Write it so that somebody who knows nothing understands it."
- *Waking for nothing.* A script that looks first and wakes the agent only if something is new costs nothing on quiet days. Also set a limit of wake-ups per day.
- *After a restart*, jobs ran twice. Note the time before starting: better left out once than done twice.

**Build your own.** 200 lines around a cron parser, or your scheduler with a small command in front.

**On Slack.** `chat.scheduleMessage` posts a fixed text later, but wakes nobody.
