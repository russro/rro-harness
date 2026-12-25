# A to-do list that is really kept

**What people see.** "Remind me to send the report by Friday", typed or said. Below the answer stands `📌 Saved as #12: Send the report (due 2027-01-29)`. The next briefing has it,
and "I've sent it" takes it off again.

**Why.** An agent says "I'll remember that" and forgets it with the session. Then nobody trusts the list, and nobody uses it.

**How it works.** The agent ends its answer with `"todo": [...]` in the ```` ```chat ```` block (`engine/prompts.py`). The program writes it into the table `commitments` **in the same transaction as the answer**, and it is
the program that writes "Saved". So if that line is there, the entry is. Open entries are shown to the agent with each new message and to a routine with `facts: [commitments]`.

**What went wrong**
- *"Saved!" came from the model, and nothing was.* Never let the agent confirm; let the code do it.
- *Entries nobody asked for.* Only what somebody explicitly asks to keep, not what the agent finds useful.
- *Whose is it?* If several people wrote before the answer, the agent must name the message. If it doesn't, nothing is saved, and that is said.
- *A private entry in a shared channel.* The list belongs to one person. Where others read along, only what was said in that very channel is shown.

**Build your own.** One table (person, channel, text, due, state) and one place that writes the confirmation.

**On Slack.** The same. A Slack list looks nicer, but then two lists have to agree.
