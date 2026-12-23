# What an agent has built

**What people see.** They ask "do the thing with the pictures again", and the agent knows which script that was.

**Why.** An agent builds a tool in March, and in May a new session builds it again.

**How it works.** One file per agent, `features.md`: one line per thing with what it is, when to use it in the person's words, the command, and where the details are. Each new
session starts with it. The reminder to add a line is in every prompt, and the handover at the end of a session asks once more. A daily check reports lines whose files are gone.

**What went wrong**
- *It grew.* It is read in every session, so it costs in every session. A limit of 6,000 characters, and the details go elsewhere.
- *Lines like "various improvements".* Give the form in the reminder, with an example.

**Build your own.** One file and two sentences in the prompt.

**On Slack.** The same. For the people, a canvas in the channel could show the list.
