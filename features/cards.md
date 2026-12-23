# Cards with pages

**What people see.** A report as one card with arrows and a menu. Items on a page can have answers (Yes / No / Later), and Submit sends all of them at once.

**Why.** A long report as ten messages buries the channel, and ten questions one by one are ten interruptions.

**How it works.** The pages are stored in a file under the message's ID. A click changes the page in place, without the agent. Answers collect in the same
file, and Submit gives the agent one message with all of them.

**What went wrong**
- *Buttons died with a restart*, because the pages were only in memory. Store them, and put all a click needs in the button's value.
- *Every click woke the agent.* Turning a page is the program's work; only Submit is for the agent.
- *Other agents saw an empty message.* A card is not text. In shared channels attach its text as a small file.

**Build your own.** On `ChatApp.edit`: a dictionary of pages, two buttons, one handler.

**On Slack.** Block Kit has all of it, and a modal is better for many questions. 50 blocks per message, 3,000 characters per section.
