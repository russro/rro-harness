# The server from one file

**What people see.** A new person has a channel and an agent within a minute.

**Why.** Channels, permissions, tokens and folders by hand: each new agent takes an hour, and each is a little different.

**How it works.** One YAML file lists people, channels, bots and agents. A script compares it with the server and shows what it would change; `--apply` does it. It only adds.
A second script makes an agent for a person: folder from a template, sandbox, channel, start, first message.

**What went wrong**
- *Renamed by hand on the server.* The script finds channels by name and would make a second one. Change both, or keep the ID in the file.
- *Deleting by script.* Leave it out. Whoever wants something gone does it by hand.
- *Access by role* let in more people than meant. The list of who may write is in the file, by user ID, and empty means nobody.

**Build your own.** First only the comparison, printed. It is useful by itself.

**On Slack.** An app manifest describes the bot. Channels can be made with `conversations.create`; an admin may have to approve.
