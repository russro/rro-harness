# Core

The minimum to run a Telegram-driven agent manager: a bridge that owns the bot, an MCP server
that gives agents Telegram tools, a loop that invokes the agent CLI on new messages, and a
watchdog.

```
 Telegram ◀──▶ bridge.py (HTTP :8443, SQLite) ◀──── manager_loop.py ──spawns──▶ agent CLI
                   ▲                                   (poll, prompt, cycle)       │
                   └──────────── mcp_server.py (stdio, one per agent) ◀────────────┘
 watchdog.sh: heartbeat + /api/health → restarts; alerts via backup bridge (:8444)
```

| File | What it does |
|---|---|
| `bridge.py` | Long-polls Telegram, stores every message, HTTP API (`/api/send`, `/api/messages/pending`, `/api/messages/around/{id}`, ...). Bearer-token auth on every route but `/api/health`, localhost-only `Host`. Stamps `[Name \| backend:model]` on outgoing messages; splits replies over Telegram's 4096-char limit. |
| `store.py` | SQLite schema + queries. Pending queue = `addressed=0 AND is_from_bot=0`. |
| `mcp_server.py` | `send_message`, `notify_user`, `send_file`, `get_message_context`, `get_replies_to_message`, `list_messages`, `list_downloads`. |
| `manager_loop.py` | Polls, filters, builds the prompt, runs the CLI, tracks session windows, handles `/stop`, errors, restarts. |
| `prompts/manager_prompt.md` | System prompt for the first message of each window. |
| `watchdog.sh` | Restarts a stale manager (exponential backoff between restarts) or a dead bridge (on every check, alerting after 3 in a row). |
| `start.sh` | Generates `BRIDGE_TOKEN` if missing, then starts bridge, loop, watchdog (and the backup pair with `--backup`) in tmux. |
| `notify.sh` | One-line send for scripts and agents without the MCP tools. |
| `config.py`, `lib.sh`, `log.py` | Config loader (bridge URL + token helpers), shell helpers, loguru setup. |

## Bridge API security
Every route except `/api/health` requires `Authorization: Bearer $BRIDGE_TOKEN`. The MCP
server, the loop, `rroh_notify`/`rroh_send` and the harness clients read the token from
`.env` themselves; the shell helpers pass it to curl on stdin, so it never appears in `ps`.
Requests whose `Host` is not `127.0.0.1`/`localhost`/`::1` (or `bridge.host`) get 403, which
defeats DNS rebinding. `/api/health` returns `"service": "rro-harness-bridge"`; `start.sh`
and the watchdog check for it, so another program on the port doesn't pass as the bridge.
Group/channel messages from users not in `TELEGRAM_ALLOWED_USER_IDS` (when set) are dropped
before they are stored. Telegram message ids are per chat: `around`, `replies` and
`/api/messages?message_id=` take a `chat_id`, and the loop passes it.

## Why a bridge
Telegram allows one `getUpdates` consumer per token. With several agents each running an MCP
server, they would fight over updates. The bridge is the only process that talks to Telegram;
everything else uses its HTTP API. The SQLite store also gives you history, reply-to lookups and
a queue the loop can consume exactly once.

## Pointer prompts
The first prompt of a window (system prompt + handoff + recent chat + running agents + messages)
is often 10–30 KB. Passed inline via `-p`, agents skimmed it and skipped steps. Prompts over
`manager.pointer_threshold` chars are written to `state/manager_prompts/` and the CLI gets one
line: "Read your full instructions at <path>...". Task completion went up noticeably once this
was in place.

## Persistent session windows
Fresh session per message loses context; one endless session bloats until it degrades. The loop
uses windows of `manager.cycle_messages` (default 8):

1. Message 1: fresh session, full context, previous window's handoff.
2. Messages 2..N-1: the backend's `continue` command. Prompt = new messages + nudges only.
3. Message N: prompt includes `⚠️ CYCLE ENDING`; the agent commits and writes the handoff.

A failed invocation resets the window (a broken session can't be continued safely).
`cycle_messages: 1` gives a stateless mode where every message writes a handoff.

Nudges (`manager.nudges`) are appended at the end of every prompt, including continue prompts.
Recurring corrections ("deploy, confirm, move on; never poll") stick better there than in a long
system prompt the agent read once 6 messages ago.

## Reply-to context
When the user swipe-replies to an old message, the update carries `reply_to_message_id`. The
loop inlines the original text as `_reply_to`, and the prompt tells the agent to call
`get_message_context(message_id, window=5)` when that isn't enough. Without this, agents guessed
what "do this one" referred to.

Prompt snippet (in `prompts/manager_prompt.md`, and worth copying into your `AGENTS.md`):
```
If a message has reply_to_message_id, the user is pointing at an earlier message.
_reply_to holds its text when the loop could find it; otherwise call
get_message_context(message_id=reply_to_message_id, window=5) before answering.
Never guess from the ID.
```

## Backup bridge + loop
A second bot (own token, own chat, own DB, port `backup.port`) runs the same code with
`--backup`. Uses:
- The watchdog alerts through it, since the primary may be the thing that's down.
- When the primary is rate-limited or wedged on a long task, you can still talk to a manager.

Run both loops against the same workspace only if you accept that they can edit the same files;
in practice the backup is used for status questions and restarts.

## Agent tags
`/api/set-tag` registers `backend:model` for the manager (and per subagent name). `/api/send`
rewrites `[dev — my-project] ...` to `[dev — my-project | claude:opus] ...`. Agents were wrong
about which model they ran on often enough that the tag is now stamped by the bridge, not
written by the agent.

## Failure modes
- **`/stop` didn't stop anything.** The loop killed the PID it had, which was a pipe filter;
  the CLI kept running as an orphan and raced the next invocation. Fix: the CLI runs in its own
  session (`start_new_session=True`) and `/stop` / timeouts end everything it has started (`agents/process.py`).
- **Duplicate Telegram messages.** Agents retry tool calls after slow responses. The bridge
  returns the cached result for an identical text+chat within `bridge.dedup_window_s`.
- **Messages lost on crash.** Messages are marked addressed after the agent run, so a crash
  mid-run re-delivers them on restart.
- **Bridge "Expecting value: line 1 column 1".** A relay in front of the Bot API (needed where
  `api.telegram.org` is blocked) sometimes returns an empty or HTML body on long-poll. The
  client logs the body and backs off 2 s instead of crashing.
- **Bridge startup hung on a blocked network.** `getMe` now runs inside the poll task, so the
  HTTP API comes up even when Telegram is unreachable, and the log says to set `bridge.relay_url`.
- **Bots answering each other forever in the coordination channel.** The loop skips channel
  posts that start with our own `coordination.sign_as`. See `harnesses/coordination_channel`.
- **Manager loop died on start in a restart loop.** A shell version referenced a variable
  before setting it under `set -u`; the heartbeat writer never started, so the watchdog
  restarted it forever. The Python loop beats first thing in `run()`.
- **Heartbeat kept ticking while the loop hung** (found in the pre-publication audit). A
  heartbeat thread proves the process exists, not that the loop moves. The heartbeat is
  now touched from the main loop and from `run_agent`'s wait loop, so a wedged loop goes
  stale and the watchdog restarts it.
- **`/stop` ignored behind a full batch** (audit). The stop check read the 10 oldest pending
  rows, which were the batch being worked on. It now looks only at rows newer than the batch,
  every 3 s on a monotonic clock. A bare `/stop` with nothing running is consumed without
  invoking the agent.
- **CLI hangs with no output.** The production loop also watches stream growth and kills on
  idle + CLOSE_WAIT sockets / `epoll_wait` / hung `git-remote-https` children. Not ported here.
  `manager.agent_timeout_s` (default 3600 s; 0 disables it) ends the CLI and all it has started;
  the watchdog only notices if the loop itself stops moving.
- **Long-running loop degrades.** `manager.max_invocations_before_restart` re-execs the loop;
  touching `state/manager_restart` does the same on demand (the agent is told to use the
  sentinel and never kill its own tmux session). The sentinel is checked between
  invocations, not during one: the agent usually writes it mid-run, and killing that run
  would lose its reply.
