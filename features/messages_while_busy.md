# Messages while it works

**What people see.** They write whenever they like. A correction such as "only the first table" reaches the agent in the
middle of the job. Everything else is answered in order.

**Why.** People think of things after pressing send. Waiting for a wrong job to finish wastes their time and tokens.

**How it works.** There are two levels:
1. **Queue.** Each message is stored as "not handled" before anything else happens, and marked as handled only after the
   answer is out. A crash in between means that it is answered later, not lost.
2. **Steering.** While a job runs, new messages are passed to the running agent, which sees them between two steps.
   This needs an agent CLI that accepts input during a run.

What has to wait says so and has a Cancel button of its own, so that nobody has to stop the running job to take back another one.

`engine/` has both levels. `examples/minimal_bot.py` has a queue in memory only, so a restart loses it.

**What went wrong**
- *Answered twice.* A message that was passed to the running job was still in the queue. Mark it as handled when that job ends well.
- *Passed on is not read.* A message can arrive just as the job ends. Mark it as handled only if the agent confirmed it (`Answer.read`).
- *An endless retry.* A message that makes the agent crash comes back forever. Count the tries, wait longer each time, then say so.
- *Edits.* A person corrects a message before the answer. Use the new text; if it was deleted, don't answer.

**Build your own.** Start with level 1 and SQLite. Add level 2 when people ask for it.

**On Slack.** The same. Acknowledge an event first, then store and work.
