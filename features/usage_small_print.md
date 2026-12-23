# Usage in small print

**What people see.** Under each answer: "5h: you 11%, all 78% · week: you 4%, all 22% · Opus".

**Why.** On a shared plan nobody knows who uses what, until it is empty. Seeing one's part is enough for most people to be sensible, without a limit per person.

**How it works.** One job a minute reads the plan's percentage, adds up each agent's tokens from the CLI's logs, weighted by price, and splits the percentage in that
proportion. It tells each bridge only its own part and the total.

**What went wrong**
- *Every agent asked for the usage itself*, and the endpoint answered 429. One reader, one file, everyone else reads that.
- *It is an estimate.* Use on other machines is not in the logs, and the provider doesn't say how it counts. Write "about".
- *The numbers of others are private.* The bridge never gets them, so the agent can't tell.

**Build your own.** `harnesses/usage_gate/usage_reader.py` reads the plan. The split is a sum over log files.

**On Slack.** A `context` block is the small print.
