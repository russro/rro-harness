# Sessions and handovers

**What people see.** The agent knows what was said this morning. Sometimes a small line says that a new session began,
and what was carried over.

**Why.** A fresh start for each message forgets everything. One endless conversation gets slow, expensive and worse.

**How it works.** Messages continue one session of the CLI until it ends: after an hour of quiet, above a size (120,000
tokens for us), when somebody writes `/new`, or when the prompt or the model changed. At the end the agent writes a **handover**:
what is wanted, the state, what is open, what is running, what was learned, where things are. The next session starts from
the handover and the last messages. `engine/` does this; `core/manager_loop.py` has a simpler version, which counts messages.

**What went wrong**
- *Handovers full of history.* Ask for the state and the open points, not for a diary.
- *A decision became a rumor.* Note the ID of the message in which a person decided something, so that it can be checked.
- *Finished tools were forgotten*, because each handover replaces the last. What should last goes in a separate list that every new session gets.
- *The usage limit ended sessions.* A run that fails because of a limit is not a broken session. Wait for the reset and go on with the same one.

**Build your own.** `Agent.work(prompt, session)` continues exactly one session. `ask(resume=True)` takes the latest in the folder, which goes wrong as soon as two channels share one. Add the size check and one last prompt that asks for the handover.

**On Slack.** Threads suggest one session per thread. That suits separate topics; for one agent and one person a session
per channel is simpler.
