# Search in notes and old messages

**What people see.** "What did we decide about the domain?" gets the decision and its date, not "I don't remember".

**Why.** A session knows only its own conversation. Without a search the agent asks again, or guesses.

**How it works.** `harnesses/search/search.py "domain name" "website address" "which URL"` reads the Markdown notes and the
message database, cuts them into pieces (a section; a message with its replies) and ranks them with SQLite's full-text
search. The agent gives several wordings at once, because the search finds words and not meanings.

**What went wrong**
- *A search by meaning needed a second index*, which went stale without anybody noticing. Reading everything each time takes a second or two and is never out of date. We dropped the index.
- *The question found itself*, since it is in the database too. Leave out what is being answered right now.
- *The agent didn't use it.* Say it in the prompt: look before you ask or guess, with 3 to 5 wordings.
- *It found other agents' notes* through links between folders. Stay within the agent's own workspace.

**Build your own.** SQLite with FTS5 is enough: no server, no model. Bots should search only channels whose people may
see the result.

**On Slack.** Search your own message store, not Slack: it is faster and needs no extra permission. Ask first whether your
company allows a copy of the messages, and for how long.
