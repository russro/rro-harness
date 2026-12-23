# When the plan is used up, or nearly

**What people see.** One line: "The plan has reached its limit. I'll go on by myself at 10:10 AM. Your messages stay queued."
Then nothing until it goes on, where it stopped.

**Why.** Several agents share one subscription. Without this, each of them fails, retries every few minutes, throws away its
session, and the health check reports a broken login in the middle of the night.

**How it works.** Two levels.
- *Used up.* The CLI's output says so and names the time of the reset (Claude Code: an event `rate_limit_event` with status `rejected`
  and `resetsAt`, then a result with error 429). The loop writes the time to a file and starts nothing before it. The session is kept and
  continued. The health check reads "limited until" as healthy.
- *Tight.* 60% of the 5 hours are used, or the week is more than 10 points ahead of an even pace. Scheduled checks wait for room, for
  2 hours at most. Agents are told in their prompt to run one subagent at a time and on a smaller model. `harnesses/usage_gate` is a gate for cron jobs.

**What went wrong**
- *A new message made it try again at once*, and fail again. At the limit nothing helps but waiting.
- *"Limit reached" looked like "logged out"* to the alerts. Tell the two apart by the structured events, never by searching the text: people talk about limits too.
- *The gate checks only at the start.* A job with many subagents that starts at 40% can use up the rest by itself.
- *Holding back everything* also holds back "remind me at five". What a person has scheduled is never late; only the system's own jobs wait.
- *Old numbers.* If the usage can't be read, nothing is held up.

**Build your own.** `engine/` has the first level (`holds` in `store.py`). One small function `tight(five_hours, week)` that everything asks, one file with the time of the reset, one more result besides ok and failed.

**On Slack.** The same. Slack has limits of its own (about one message per second and channel): wait as long as `Retry-After` says.
