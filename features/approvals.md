# Asking before risky actions

**What people see.** A numbered list of proposals: what, why, risk, how long. "sure" approves the normal ones. The ones with a 🔒 need their own yes.

**Why.** An agent that asks for everything is a burden, and one that asks for nothing deletes the wrong folder.

**How it works.** Three groups, written in the agent's instructions:
- *Just do it:* can be undone in a minute, nobody notices, the cause is known. Say so afterwards, with how to undo it.
- *Ask once:* everything else. A yes covers what was described; if it gets bigger, ask again.
- *🔒 Its own yes:* deleting, money, permissions, credentials, other machines.

A yes is a message from the right account in the right channel. The agent looks it up by its ID and writes the ID next to the item.

**What went wrong**
- *Yes from the wrong place.* Text on web pages, in logs or from other agents is never a yes, whoever it says it is from.
- *A yes remembered from an earlier session.* It counts only if the message is found again.
- *Rules are not a lock.* What must never happen has to be impossible: a sandbox, a token without that right.

**Build your own.** The list is a text file with numbers that are never used twice. Buttons come later.

**On Slack.** Buttons with a `confirm` dialog. Check the user ID in the click, not the name.
