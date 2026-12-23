# Edits and deletions

**What people see.** They correct a message and the agent goes by the new text. They delete one before the answer, and it is not answered.

**Why.** People fix typos and change their minds. An agent that answers the old text looks deaf.

**How it works.** The app sends edits and deletions as events, and the message store follows. Nothing is removed: a deleted message keeps its text and gets a
time, an edited one keeps the old version in a second table. A job compares the store with the app's history every 15 minutes, for what the live connection missed.

`engine/` does it more simply: the new text replaces the old one, and what is deleted is gone, text included. `SlackChat` compares with the history at every new connection and every 10 minutes.

**What went wrong**
- *The agent's own edits came back as events.* A live status changes every few seconds. Skip what bots edit.
- *"Not in the history" is not "deleted".* Call it deleted only if the app has given you the stretch around it.
- *Quiet data collection.* That deleted messages are kept has to be decided by a person and told to the people who write there.

**Build your own.** Two more events and one table. Start without the comparison job.

**On Slack.** `message_changed` and `message_deleted` are subtypes of the message event. Workspaces can have retention rules: follow them.
