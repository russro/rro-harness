# A second app as the spare

**What people see.** Nothing, as long as the main app works: no copies, no second set of notifications. If it doesn't respond, answers, status and
finished jobs arrive in the other app, and they can write there; the agent still knows what the talk was about.

**Why.** An outage of the chat app cuts people off from agents that are working fine. Two apps side by side all the time are worse, though: everything
arrives twice, and nobody knows where to answer.

**How it works.** `WithSpare` in `chat/spare.py` joins two `ChatApp`s into one. It sends to the main one. If that raises `Unreachable`, the message goes to the place
named for its channel in the other app. There is one agent with one session, so the conversation goes on.
Whoever writes in the spare app while the main one works gets the answer there, and sees the steps [at home](one_home.md).

**What went wrong**
- *We sent everything to both apps* while moving from one to the other. The agent's work then showed in whichever copy woke it, not where its person was looking.

**Watch out for**
- *Refused is not gone.* "Too long" or "not allowed" must stay an error for the agent, or it never learns to do it differently. Only no connection, a timeout or
  a server error (5xx) counts as gone. Hence the two exceptions, `ChatError` and `Unreachable`.
- *Sending can work while receiving is dead.* People's messages then arrive nowhere, and nothing is raised. Watch the age of the
  connection too (`chat/spare.py` doesn't); our bridge calls it gone after 60 seconds, since shorter gaps close by themselves.
- *What is meant for other agents* has no business in a person's private chat. Name the channels that have a spare, and leave out the rest.

**State.** `chat/spare.py` is tested with stand-ins. Our own version, built into the bridge, is new too: it has not been through a real outage yet.

**Build your own.** Start with one alert that reaches you by another way than the chat. Add the spare when an outage has really cost you something.

**On Slack.** Slack would be the main app. The spare can be anything your company allows, also plain mail: a `ChatApp` that only sends is enough to hear from the agent.
