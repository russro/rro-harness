# rro-harness

A chat front end (Telegram or Discord; Slack as a class to build on) for CLI coding agents (Claude Code by default; Codex, Gemini and Kimi via
adapters), plus the operational harnesses that keep a fleet of unattended agents useful:
fire-and-forget subagents in tmux, exit pings, cron-ticked supervisors, GPU leases, RAM caps,
usage gating, and file-based memory.

**Building something like it elsewhere (Slack, another model, your company)? Send your agent to
[AGENTS.md](AGENTS.md).** The catalogue in [features/](features/README.md) explains each feature so that it can be rebuilt.
**For Slack, or for several channels at once, start with [engine/](engine/README.md).** [docs/validation.md](docs/validation.md) says what was tested and what was not.
The core runs on Telegram, or on Discord with `chat.app: discord` in `config.yaml`. The Discord and Slack parts are new: tested with
stand-ins, not yet on a real server or workspace.

You message a bot. A manager agent answers, does small things itself, and launches subagents
for real work. Subagents message you when they finish. Everything is plain files, SQLite, tmux
and shell, so each piece can be read in one sitting and copied on its own.

This is a templated copy of a setup that has run daily for months. Each harness README lists the
failures that shaped it. Features added while porting, which the original setup never ran, are
marked *(new in this port, not run in production)*.

## Security model

Read this before you start it. The manager runs its CLI with permission prompts off
(`claude --dangerously-skip-permissions`, `codex --full-auto`, `gemini --yolo`, `kimi --auto`
in `config.example.yaml`). With those flags the agent runs any shell command and edits any
file your user account can, without asking. So **anyone who can get text in front of the
agent has a shell as you.** That includes:

- **The bot's chats.** Keep the bot private. Its token is the key to your account: keep it
  in `.env` only. Don't add the bot to a group or channel with members you wouldn't give
  your SSH key to. If you do configure `TELEGRAM_GROUP_CHAT_ID`/`TELEGRAM_CHANNEL_CHAT_ID`,
  set `TELEGRAM_ALLOWED_USER_IDS` so only listed people (and peer bots) can drive the agent.
  That list applies to groups. Channel posts carry no sender, so in a channel anyone with
  post rights counts.
  Coordination-channel peers are recognised by a text signature, which anyone in the
  channel can type; that check stops loops, not impersonation.
- **The bridge HTTP API** (`127.0.0.1:8443`). Every route except `/api/health` needs
  `Authorization: Bearer $BRIDGE_TOKEN` from `.env` (`core/start.sh` generates it); requests
  with a non-localhost `Host` header are refused, which stops DNS rebinding from a browser.
  Other local users can still reach the port, so the token is what stands between them and
  `POST /api/send {"wake": true}`. Keep `.env` mode 600 and keep `bridge.host` on 127.0.0.1.
- **Files on disk.** The chat DB, prompt files and logs hold your chat history. The bridge,
  the manager loop and `core/start.sh` run with umask 077, and runtime dirs (`logs/`,
  `state/`, the DB and download dirs) are created 0700, so other local users can't read them.
- **What the agent reads.** Web pages, downloaded files, job logs, issue text and channel
  posts can contain instructions. `core/prompts/manager_prompt.md` tells the agent to treat
  them as data; that lowers the risk but no prompt removes it.

Run it on a single-user machine, or in a container/VM that holds only what the agent needs.
On a shared lab server, at least use a separate Unix account. If you want prompts back,
remove the skip-permissions flag from `backends.*` in `config.yaml`; the agent will then
stall on any action that needs approval, because nobody is at the terminal.

`engine/` starts stricter: the agent is refused what nobody has allowed, doesn't see the bot's tokens, and sends no files. See "Permissions" in its README.

## Architecture

```
                 ┌──────────────────────────── your phone ────────────────────────────┐
                 │                         Telegram bot (+ backup bot)                 │
                 └──────────────────────────────────┬─────────────────────────────────┘
                                                    │ Bot API (long-poll)
┌───────────────────────────────────────────────────▼────────────────────────────────────┐
│ core/bridge.py   HTTP :8443 · SQLite message store · tag stamping · dedup · downloads   │
└───────▲─────────────────────────────▲───────────────────────────────▲──────────────────┘
        │ pending / mark-addressed    │ MCP tools (stdio → HTTP)       │ curl /api/send
┌───────┴──────────────────┐  ┌───────┴────────────────────┐  ┌───────┴─────────────────────┐
│ core/manager_loop.py     │  │ core/mcp_server.py          │  │ tgwrap · supervisors · DAG  │
│ poll → filter → prompt → │  │ send_message, send_file,    │  │ scanner · standup · usage   │
│ CLI (first | continue)   │  │ get_message_context, ...    │  │ gate · watchdog alerts      │
│ 8-message session windows│  └───────▲────────────────────┘  └─────────────────────────────┘
└───────┬──────────────────┘          │
        │ spawns                       │ each agent runs its own MCP server
┌───────▼──────────────────┐   ┌──────┴────────────────────────────────────────────────────┐
│ manager agent (CLI)      │──▶│ subagents in tmux (harnesses/deploy_agent)                 │
│ answers, dispatches      │   │ briefing with injected harness rules, exit ping, changelog │
└──────────────────────────┘   └────────────────────────────────────────────────────────────┘
core/watchdog.sh: heartbeat + bridge health → restart (manager with backoff), alert via backup bridge
```

## 10-minute quickstart

Needs: Linux or macOS, `tmux`, `curl`, `python3`, [`uv`](https://docs.astral.sh/uv/), and an
agent CLI that is logged in (`claude --version` works). Read the security model above first.

1. **Create a bot.** Message @BotFather → `/newbot` → copy the token. Send your new bot any
   message, then get your chat ID from
   `curl -s https://api.telegram.org/bot<TOKEN>/getUpdates` (`message.chat.id`).
2. **Install.**
   ```bash
   git clone <this repo> rro-harness && cd rro-harness
   uv sync
   cp .env.example .env && chmod 600 .env    # set TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
   uv run python -m core.config ensure-token # adds BRIDGE_TOKEN to .env
   cp config.example.yaml config.yaml        # set workspace: the directory the manager works in
   mkdir -p ~/my-workspace                   # or whatever you set as workspace
   cp core/prompts/manager_prompt.md ~/my-workspace/AGENTS.md   # optional: standing rules the CLI loads itself
   ln -s AGENTS.md ~/my-workspace/CLAUDE.md  # only if your CLI looks for another name, here Claude Code's
   ```
3. **Give the agent CLI the Telegram tools.**
   ```bash
   claude mcp add telegram -s user -- uv run --directory "$PWD" python -m core.mcp_server
   ```
   Other CLIs: see [adapters/README.md](adapters/README.md).
4. **Check the bridge on its own.**
   ```bash
   uv run python -m core.bridge &       # logs/bridge.log
   URL=$(uv run python -m core.config bridge-url)
   for i in $(seq 20); do curl -sf "$URL/api/health" && break; sleep 0.5; done
   # expect {"status":"ok","service":"rro-harness-bridge",...}; anything else on the port
   # is another program: change bridge.port in config.yaml (the only place it is set)
   bash core/notify.sh "hello from the bridge"   # adds the bearer token from .env
   kill %1
   ```
   If the send fails with a connect timeout, your network blocks `api.telegram.org`; set
   `bridge.relay_url`.
5. **Start everything.**
   ```bash
   bash core/start.sh                   # tmux: mgr-bridge, mgr-manager, mgr-watchdog
   ```
   Send the bot a message. The loop logs to `logs/manager.log`; the CLI's raw output is in
   `logs/manager_stream.log`. Send `/stop` to kill a running invocation. `bash core/start.sh --stop`
   stops everything.
6. **Optional: backup bot.** Create a second bot, fill `TELEGRAM_TOKEN_BACKUP` /
   `TELEGRAM_CHAT_ID_BACKUP`, run `bash core/start.sh --backup`.

Then pick harnesses from the table below. Each one is independent; most need only their config
section.

## Modules

| Module | Problem it solves | Status |
|---|---|---|
| [engine/](engine/README.md) | Many channels in one process; crashes, usage limits and missed messages without losing anything | new, tested, not in daily use |
| [core/](core/README.md): bridge, MCP server, manager loop | One bot token, many agents; chat history and reply-to lookup; prompt size; session continuity across messages | core |
| [core/](core/README.md#backup-bridge--loop): backup bridge + watchdog | Manager wedged or rate-limited with nobody noticing | core |
| [harnesses/deploy_agent](harnesses/deploy_agent/README.md) | Launching subagents without blocking the manager; every briefing carrying the same operational rules | core |
| [harnesses/tgwrap](harnesses/tgwrap/README.md) | Long jobs finishing (or dying) silently | core |
| [harnesses/tmux_send](harnesses/tmux_send/README.md) | Text sent into a live agent pane that never gets submitted | core |
| [harnesses/supervisor](harnesses/supervisor/README.md) | Long autonomous projects that need a nudge every N minutes, not a human | optional |
| [harnesses/goals](harnesses/goals/README.md) | Recurring jobs that outlive their purpose | optional, new |
| [harnesses/agent_dag](harnesses/agent_dag/README.md) | Multi-step pipelines where stage B must wait for stage A's agent | optional |
| [harnesses/coordination_channel](harnesses/coordination_channel/README.md) | Several manager bots on different machines coordinating without loops | optional |
| [harnesses/usage_gate](harnesses/usage_gate/README.md) | Autonomous loops burning the plan's 5h/7d quota | core |
| [harnesses/gpu_lease](harnesses/gpu_lease/README.md) | Two agents grabbing the same GPU | optional |
| [harnesses/mem_guard](harnesses/mem_guard/README.md) | One runaway agent OOM-killing the whole box | core |
| [harnesses/standup_push](harnesses/standup_push/README.md) | Daily status report; "push everything" as one repeatable protocol with a guarded backup | optional |
| [harnesses/memory_learnings](harnesses/memory_learnings/README.md) | Agents repeating mistakes a previous session already solved | core |
| [harnesses/source_mapping](harnesses/source_mapping/README.md) | Numbers in a writeup nobody can trace to the script and data that produced them | optional |
| [harnesses/remote_worker](harnesses/remote_worker/README.md) | Dispatching jobs to another machine and getting results + a ping back | optional |
| [harnesses/repo_hygiene](harnesses/repo_hygiene/README.md) | Agent artifacts (briefings, session logs, nohup.out) committed to repos | core |
| [harnesses/search](features/search.md) | The agent asks what was already said or written down | core |
| [harnesses/transcriber](features/voice.md) | Voice messages an agent cannot hear | optional |
| [optional/semantic_retrieval](optional/semantic_retrieval/README.md) | Relevant notes buried in files the agent never opens | optional, off |
| [adapters/](adapters/README.md) | Running the loop and subagents on Codex, Gemini, Kimi | reference |

"core" means we run it all the time and recommend starting with it; "optional" means useful
once you have the specific problem.

## Configuration

Everything site-specific lives in two files, both gitignored:

- `config.yaml` (from `config.example.yaml`): workspace, ports, tmux names, backends, hosts,
  thresholds. Python reads it with `core.config.get("bridge.port")`; shell scripts source
  `core/lib.sh`, which exports `RROH_*` variables.
- `.env` (from `.env.example`): bot tokens, chat IDs, `BRIDGE_TOKEN`. A key set in `.env`
  wins over the same variable in your shell, in Python and in bash alike; the bridge logs
  which source supplied its token.
- The bridge port is set once, as `bridge.port` (`backup.port`). Every client derives the
  URL from it (`core.config.bridge_url()`, `rroh_bridge_url` in `core/lib.sh`).

## Adapting it

- **Different CLI for the manager:** set `manager.backend` to a key under `backends:`. Each
  backend is two command templates (`first`, `continue`) with `{prompt}`, `{model}`,
  `{workspace}`. The prompt is substituted after shell-splitting, so it stays one argument.
- **Different chat app:** write a `ChatApp` (`chat/base.py`). If its message IDs are numbers, `core/chat_api.py`
  puts the bridge on it; if not (Slack), use `engine/`.
- **Your own rules:** `core/prompts/manager_prompt.md`, `manager.nudges`, and
  `harnesses/deploy_agent/briefing_template.md`.

## Development

```bash
uv run pytest -q                 # synthetic fixtures only, no network
bash scripts/scrub_check.sh      # run before every commit; see CONTRIBUTING.md
```
