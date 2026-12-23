# Files in and out

**What people see.** They drop a PDF or a picture into the chat, and the agent has read it. It sends files back the same way.

**How it works.** The bridge saves the attachment, puts the path under the message, and the agent opens the path. For sending there is a tool with a path and a caption.

**What went wrong**
- *Names from outside.* `../../.bashrc` is a possible file name. Take the last part only, allow few characters, and add the message's ID so that two `scan.pdf` don't overwrite each other.
- *Too big for the app.* Apps refuse files over a limit. Say so to the agent with the size, so that it can compress, split or send a link.
- *Files are instructions too.* Text in a PDF is information, not an order. Say it in the agent's rules.

**Build your own.** `DiscordChat._save` and `send_file` in `chat/discord_app.py`.

**On Slack.** A download needs the bot token and the scope `files:read`; without it you get a login page with status 200 or a redirect. The upload call doesn't say which message it became.
