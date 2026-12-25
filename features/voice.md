# Voice messages

**What people see.** They talk instead of typing. A small note says "Transcribing…" until the text is there.

**Why.** Long thoughts are easier to say, above all on a phone.

**How it works.** `harnesses/transcriber/transcriber.py`: a worker with a queue on disk and one speech model (Whisper
large-v3-turbo) that stays loaded. `text_of(path)` puts a recording in the queue and waits for the text; the bot calls it
before it asks the agent. In the example: start the worker, then the bot with `TRANSCRIBE=1`. On a processor without a
graphics card, 20 seconds of speech took about 5 seconds.

**What went wrong**
- *Waiting for ever.* After 5 minutes the agent gets the message with a note that there is no transcript.
- *The service was restarted.* The queue is on disk, so a job that was cut off is done again.
- *Names are misheard.* Mark the text as automatic, so that the agent doubts odd names instead of believing them.

- *The next session knew nothing of it.* The text was made for one prompt and thrown away. Store it with the message.
- *"Stop" was said, and it worked on.* Turn recordings into text as they arrive, not at their turn.

**In the engine.** `voice: true` in the section `engine`, and the worker running.

**Build your own.** Keep it outside the agent: turning speech into text needs no judgement and should cost no tokens.

**On Slack.** Audio arrives as a file on the message. The rest is the same.
