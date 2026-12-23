# Buttons and questions

**What people see.** "Which version?" with two buttons. One tap, and the agent goes on. The buttons then disappear and the
choice stays visible.

**Why.** On a phone a tap is easier than a sentence, and the answer is never ambiguous.

**How it works.** The agent asks and **ends its run**. It doesn't wait. The click arrives later as a normal message, such
as `[clicked "Version 2" on: "Which version?"]`, and starts the next run. So a question can stay open for days and
costs nothing meanwhile.

**What went wrong**
- *An agent that waits* blocks its queue and holds a session open for nothing.
- *Dead buttons after a restart*, when the program kept them in memory. Put all that is needed into the button's value and handle clicks in one place, as `on_interaction` in `chat/discord_app.py` does.
- *"This interaction failed".* The app wants a sign within 3 seconds. Acknowledge first, then work.
- *Buttons never expire by themselves.* Somebody scrolls up, taps by accident, and the agent acts on a question from months ago. So after 2 days (`ANSWER_WITHIN` in `chat/base.py`) a click only gets a note that the question has expired, and the agent hears nothing. The age is in the message itself: Discord's IDs and Slack's `ts` contain the time. A Stop button always works. If you also take a 👍 as an answer, check its age too.
- *Too many questions.* Tell the agent to ask only what it can't find out, with its recommendation first.
- *A tap is not proof.* For risky actions check who clicked and in which channel, and repeat what exactly will happen.

**Build your own.** Give the agent one tool, `ask_question(question, options)`, which returns at once.

**On Slack.** Block Kit buttons with `action_id` and `value`. Acknowledge within 3 seconds, then `chat.update` the message
without its buttons.
