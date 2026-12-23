# Alerts and stand-ins

**What people see.** One 🔴 when something is broken, one 🟢 when it works again. If an agent is silent, another one says
that it takes over.

**Why.** An agent that is down cannot report that it is down.

**How it works.** A plain script, without AI, runs every minute. It looks at each agent (is the loop alive, do runs fail, are
messages waiting), the disk and the backup. It posts after three failures in a row, and once more when it is over. Two
machines that can't reach each other watch through the chat: each edits one "last seen" message, and the other reads it.
A file says who is on duty. Before each change an agent asks that file, so that two never repair the same thing.

**What went wrong**
- *A usage limit looked like a breakdown.* Runs failed, stand-ins woke up and hit the same limit, and people were told to log in on the machine. A limit needs its own message, "back at 10:10", and no stand-in. `Answer.problem` tells the two apart.
- *Alarms at every hiccup.* Wait for three in a row.
- *The alarm used the broken path.* Have a second way to reach a person.

**Build your own.** First the script with one check and one message. Stand-ins only when you have two agents that can do
the same job.

**On Slack.** The same. Give the script its own token, so that it doesn't depend on the agents.
