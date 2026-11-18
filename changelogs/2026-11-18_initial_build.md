# 2026-11-18: initial build

First version of the repo: a templated, scrubbed copy of a production Telegram + agent-CLI
manager setup, plus the harnesses around it.

## Included

**core/** (all tested)
- `bridge.py`: Telegram long-poll → SQLite, HTTP API, tag stamping, send dedup, file
  downloads, `wake` sends, reply-to lookups (`/api/messages/around`, `/api/replies`).
  `--backup` runs a second bot on its own port and DB.
- `mcp_server.py`: 7 tools over the bridge, including `get_message_context`.
- `manager_loop.py`: Python port of the shell loop. Pending queue, personal/channel
  filtering, reply-to inlining, pointer prompts, N-message session windows with
  `CYCLE ENDING` handoff, nudges, `/stop` and timeouts that kill the CLI's process group,
  rate-limit/auth classification with pause, restart sentinel, self-restart, heartbeat,
  optional semantic context.
- `watchdog.sh`: heartbeat + bridge health with backoff, alerts through the backup bridge.
- `start.sh`: brings up everything in tmux.
- `config.py` / `lib.sh` / `log.py`: one config file for Python and shell, loguru logs.

**harnesses/**: deploy_agent (+ briefing template with injected rules), tgwrap, tmux_send,
supervisor, agent_dag, coordination_channel (loop guard, wired into the loop when a channel
is configured), usage_gate, gpu_lease, mem_guard, standup_push (incl. restic backup with
shrink guard), memory_learnings, source_mapping, remote_worker (`rworker`), repo_hygiene.
Each has a README with problem, pattern, prompt snippets and failure modes.

**optional/semantic_retrieval**: flat numpy index over learnings, pluggable embedders
(hash / sentence-transformers / ollama), incremental rebuild, `inject` hook used by the loop
when `semantic_retrieval.enabled`. Designed around the OOM and lock incidents of the earlier
vector-DB memory layer, which is why that layer is off in production.

**adapters/**: per-CLI notes (Claude Code, Codex, Gemini, Kimi, plus Cursor and Q briefly)
and `backends.example.yaml`.

**Checks**: `scripts/scrub_check.sh` (generic patterns + local gitignored denylist +
gitleaks via stdin), and `.github/workflows/checks.yml` running pytest, the generic scrub and
gitleaks in CI. 195 tests, all synthetic.

## Verified
- `uv run pytest -q`: 195 passed.
- `scripts/scrub_check.sh`: clean on every commit.
- Quickstart against the code: the bridge health and send endpoints, `claude mcp add ... uv run
  --directory` (MCP initialize handshake answered), and `core/start.sh` bringing up the
  bridge, loop and watchdog in tmux with a scratch config. A pending message went through the
  loop to a fake backend via a pointer prompt and was marked addressed; the watchdog check
  passed. Not tested: a real Telegram round trip (this machine reaches Telegram only through a
  relay, and a test bot token was not used) and a real CLI invocation from the loop.

## Stubbed / not ported
- Idle-hang detection in the loop (CLOSE_WAIT sockets, `epoll_wait`, hung `git-remote-https`):
  only `agent_timeout_s` + watchdog. Documented in core/README.md.
- Per-agent `--resume <session-id>` capture in deploy_agent (CLI-specific).
- `remote_worker` HTTP transport is client-only (contract documented, no server).
- `backends.example.yaml` priority / per-combo exhaustion routing: documented, not read by
  the loop. The loop uses the single `manager.backend`.
- The usage-header line the production bridge puts on manager replies (it lives in
  usage_gate's reader now; not injected by the bridge).
- gpu_lease omits the production floor-card / priority / nvidia-smi reaper logic.

## Open questions
1. Repo name and public URL: the README says `git clone <this repo>`. Fill in once it's public.
2. `push.sh --auto-commit` is off by default (the agent writes real commit messages).
   Keep it that way?
3. `mem_guard.slice` defaults to `rroh-agents.slice` so it can't clobber an existing
   `agents.slice` unit on a machine that already has one.
4. Harness failure-mode sections come from the production protocol docs. Where a doc stated a
   rule without the incident, it is written as a rule. Worth a skim by someone who remembers
   the incidents.
5. Adapters: `--help` output says Gemini and Kimi 2.x support MCP now, contradicting the
   production backend notes. Codex `--full-auto` blocks network, so its curl fallback fails
   inside the sandbox.
6. Git history: commit author is the configured git user. Check that's the identity you want on
   a public repo before flipping it.
