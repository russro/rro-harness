# rro-harness

A Telegram front end for CLI coding agents (Claude Code by default; Codex, Gemini and Kimi via
adapters), plus the operational harnesses that keep a fleet of unattended agents useful:
fire-and-forget subagents in tmux, exit pings, cron-ticked supervisors, GPU leases, RAM caps,
usage gating, and file-based memory.

You message a bot. A manager agent answers, does small things itself, and launches subagents
for real work. Subagents message you when they finish. Everything is plain files, SQLite, tmux
and shell, so each piece can be read in one sitting and copied on its own.

This is a templated copy of a setup that has run daily for months. Each harness README lists the
failures that shaped it.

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
core/watchdog.sh: heartbeat + bridge health → restart with backoff, alert via backup bridge
```

## 10-minute quickstart

Needs: Linux or macOS, `tmux`, [`uv`](https://docs.astral.sh/uv/), and an agent CLI that is
logged in (`claude --version` works).

1. **Create a bot.** Message @BotFather → `/newbot` → copy the token. Send your new bot any
   message, then get your chat ID from
   `curl -s https://api.telegram.org/bot<TOKEN>/getUpdates` (`message.chat.id`).
2. **Install.**
   ```bash
   git clone <this repo> rro-harness && cd rro-harness
   uv sync
   cp .env.example .env                 # set TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
   cp config.example.yaml config.yaml   # set workspace: the directory the manager works in
   mkdir -p ~/my-workspace              # or whatever you set as workspace
   ```
3. **Give the agent CLI the Telegram tools.**
   ```bash
   claude mcp add telegram -s user -- uv run --directory "$PWD" python -m core.mcp_server
   ```
   Other CLIs: see [adapters/README.md](adapters/README.md).
4. **Check the bridge on its own.**
   ```bash
   uv run python -m core.bridge &       # logs/bridge.log
   curl -s localhost:8443/api/health    # {"status":"ok",...}
   curl -s -X POST localhost:8443/api/send -H 'Content-Type: application/json' \
        -d '{"message":"hello from the bridge"}'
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
| [core/](core/README.md): bridge, MCP server, manager loop | One bot token, many agents; chat history and reply-to lookup; prompt size; session continuity across messages | core |
| [core/](core/README.md#backup-bridge--loop): backup bridge + watchdog | Manager wedged or rate-limited with nobody noticing | core |
| [harnesses/deploy_agent](harnesses/deploy_agent/README.md) | Launching subagents without blocking the manager; every briefing carrying the same operational rules | core |
| [harnesses/tgwrap](harnesses/tgwrap/README.md) | Long jobs finishing (or dying) silently | core |
| [harnesses/tmux_send](harnesses/tmux_send/README.md) | Text sent into a live agent pane that never gets submitted | core |
| [harnesses/supervisor](harnesses/supervisor/README.md) | Long autonomous projects that need a nudge every N minutes, not a human | optional |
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
| [optional/semantic_retrieval](optional/semantic_retrieval/README.md) | Relevant notes buried in files the agent never opens | optional, off |
| [adapters/](adapters/README.md) | Running the loop and subagents on Codex, Gemini, Kimi | reference |

"core" means we run it all the time and recommend starting with it; "optional" means useful
once you have the specific problem.

## Configuration

Everything site-specific lives in two files, both gitignored:

- `config.yaml` (from `config.example.yaml`): workspace, ports, tmux names, backends, hosts,
  thresholds. Python reads it with `core.config.get("bridge.port")`; shell scripts source
  `core/lib.sh`, which exports `RROH_*` variables.
- `.env` (from `.env.example`): bot tokens and chat IDs.

## Adapting it

- **Different CLI for the manager:** set `manager.backend` to a key under `backends:`. Each
  backend is two command templates (`first`, `continue`) with `{prompt}`, `{model}`,
  `{workspace}`. The prompt is substituted after shell-splitting, so it stays one argument.
- **Different chat app:** replace `TelegramAPI` in `core/bridge.py`. The HTTP API, store,
  MCP server and loop don't know about Telegram.
- **Your own rules:** `core/prompts/manager_prompt.md`, `manager.nudges`, and
  `harnesses/deploy_agent/briefing_template.md`.

## Development

```bash
uv run pytest -q                 # synthetic fixtures only, no network
bash scripts/scrub_check.sh      # run before every commit; see CONTRIBUTING.md
```
