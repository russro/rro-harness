# Jobs that report back

**What people see.** "✅ nightly backup, 12 min", or ❌ with the last lines of the error. Only failures ping.

**Why.** Long jobs end, or die, when nobody is looking. An agent that sits and polls uses tokens for nothing.

**How it works.** A wrapper runs the command and posts at the end: `wrap --label nightly -- bash nightly.sh`. Output and
exit code stay those of the command. With `--wake` the message also starts the agent, which checks the result and tells
its person. `harnesses/tgwrap` is the version without waking.

**A regular look at everything that runs.** A fixed time limit fits no two jobs. Instead, a script lists all jobs every few hours: running, ended without a report, and
**no change since the last look** in output, processor time, files or cost. Also processes whose starter is gone. The agent reads the last steps of those that
run, because no script sees that a job repeats itself. The person hears of it only when something is wrong.

**What went wrong**
- *The chat was down*, and the job didn't run. The wrapper must run the job in any case and only then care about posting.
- *A killed job says nothing.* `kill -9` and power cuts also end the wrapper. For jobs that matter, something else must notice that no result came.
- *Noise.* Too many ✅ and people stop reading, also the ❌.
- *The wake-up reached the wrong app*, and the agent's work showed there. It belongs in the agent's [home](one_home.md).
- *Every wake-up costs tokens.* Use it only when somebody has to look at the result.

**Build your own.** One file without dependencies, so that cron, tmux and every agent can use it.

**On Slack.** An incoming webhook is enough for posting. Waking the agent goes through your own service, not through Slack.
