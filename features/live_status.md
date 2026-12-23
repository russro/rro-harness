# Live status and Stop

**What people see.** Right after a message comes 👀. Then one message says "Working · 25 s" and counts, with a Stop
button. It goes away when the answer comes.

**Why.** Jobs take from seconds to an hour. Without a sign people write again, or think it is broken. And people need a
way to stop a wrong turn that doesn't depend on the agent listening.

**How it works.** `MinimalBot.answer` sends the status, a clock edits it every few seconds, and `finally` removes it, also
after an error. Stop is handled outside the agent: it ends everything the run has started. The richer version shows the current step
and keeps all steps in a thread under the message.

**What went wrong**
- *Stop did nothing.* It ended the outer process while what that had started went on. Ending its process group helps, but not enough:
  Claude Code gives each shell command a session of its own, so background jobs of finished commands live on. `Tree` in `agents/process.py` finds them.
- *Stop waited for the job.* The code that receives events was also doing the work. Receive and work in separate tasks.
- *The status stayed for ever* after a crash. Look for old ones at the start and remove them.
- *Threads showed as unread.* On Discord, whoever wrote the message is put into the thread under it. Take them out again.
- *A new message per step* pings people each time. Edit one message instead.

**Build your own.** Sending, editing, deleting and one button are enough. Every 3 to 5 seconds is lively enough and
stays within rate limits.

**On Slack.** `chat.update` allows 50 or more edits a minute per workspace, shared by all channels: one edit every 5
seconds is fine for a few jobs at once, not for many. For threads of an assistant there is a built-in status
(`assistant.threads.setStatus`), which ends after two minutes without a message, so refresh it. The documentation names
`agents.sessions.setStatus` as its successor. A Stop button must be acknowledged within 3 seconds.
