# For the agent reading this

This repository shows how to let people talk to CLI coding agents through a chat app, and how to let
several such agents work together. You were probably sent here to build something like it elsewhere.
**Take ideas and small files, not the whole repository.** Another chat app, another model or another
company's rules are normal: adapt.

## How to use it
1. Read `features/README.md`: one line per feature. Pick with your person what they need.
2. Read the page of each one you picked. It says what people see, how it works, what went wrong before
   and how to build an equivalent. You can build from the page alone.
3. Read `chat/base.py` and `agents/base.py`, the two abstract classes that everything hangs on.
   `examples/minimal_bot.py` joins them in one file. Start your own version from that.
4. **For Slack:** `chat/slack_app.py` is ready to try, with its setup at the top of the file. Join it with `examples/minimal_bot.py`, and read
   the part "On Slack" of each page you picked. Nobody has run it on a real workspace yet: start in a test channel, and expect to fix something.
5. For another chat app: copy `chat/memory.py`, fill in the methods, and run the tests against it.

## Before you build
Whoever can write to the agent can run commands as the account it runs under. Read "Security model" in
`README.md`. Ask your person who may write to it, on which machine it runs, and whether their employer
allows an agent with a shell there. Don't choose these for them.

## Map
| Where | What | State |
|---|---|---|
| `features/` | The catalogue | complete for what we run |
| `chat/` | `ChatApp` and its versions: `memory.py`, `discord_app.py`, `slack_app.py`; `spare.py` joins two | new, tested with stand-ins, not on a real server or workspace |
| `agents/` | `Agent`; `CommandAgent` runs any CLI from a template | new, tested with stand-ins |
| `examples/` | A bot in one file | new, tested with stand-ins |
| `core/` | Bridge, message store, loop, watchdog. Telegram, or Discord through `chat_api.py` | Telegram in use; Discord new, tested with stand-ins |
| `harnesses/` | Subagents, supervisors, usage gate, GPU leases, search, voice, backup and more, each on its own | most in use; `search/` and `transcriber/` are fresh ports of code in use |

If you change this repository itself: `CONTRIBUTING.md`.
