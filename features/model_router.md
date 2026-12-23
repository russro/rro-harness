# Which model answers

**What people see.** Nothing, or the model's name in small print. "use opus" in a message always works.

**Why.** Most messages are small, and a small model answers them well enough for less.

**How it works.** `harnesses/model_router/router.py`: rules on length, files, code and words for work. Small goes to the small model, work to the
large one, the unclear to the large one at low effort. It chooses when a session starts and only goes up after that: a bigger job comes, the person says
it was wrong, or the last run failed or took many steps. Every choice and its outcome is one line in a log, without the text.

**What went wrong**
- *Expecting too much.* Replayed over a week of real use, rules like these would have saved about 9%. The money is in the long jobs, not in the good mornings.
  Setting the large model to low effort is simpler and may do as much: compare before you build.
- *Switching back and forth.* Every model has a cache of its own, so each switch reads the whole conversation again at full price.
- *The handover was written by the wrong model.* What continues a session has to use that session's model.
- *A changed model looked like changed settings* and ended the session. Compare with what the agent is set to, not with what the router took.

**Build your own.** `engine/` asks the router and only writes down what it says, until you set `router: on`. Start with a router that only takes notes, and replay old messages through it. Then you know what it would save before anybody
feels it. The log is also what you need to calibrate a small decision model (such as Beveridge or OpenJev), if the rules turn out too crude.

**On Slack.** The same.
