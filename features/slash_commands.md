# Slash commands

**What people see.** `/new` for a fresh start, `/stop`, `/help`, in the app's own menu.

**Why.** These have to work also when the agent is busy or stuck, so no agent answers them.

**How it works.** One bot holds the menu and writes the command into the channel. From there it travels like a typed message, so typing `/new` works as well. The loop
looks for commands before it starts the agent, and also while one is running.

**What went wrong**
- *Several bots, several menus.* With one bot per agent, each command was in the list many times. Only one bot registers them.
- *"/new plan my week"* is a command and a question. Do the first, then pass on the second.

**Build your own.** A list of words that the loop answers itself. The app's menu is optional.

**On Slack.** Slash commands belong to the app and don't work in threads. `/new` could be taken by another app: choose a prefix.
