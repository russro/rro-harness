# Adapters: running the loop and subagents on other agent CLIs

The manager loop and `deploy_agent` only need five things from a CLI:

1. a one-shot headless mode that prints the reply and exits,
2. a way to skip permission prompts (nobody is at the terminal),
3. a model flag,
4. a meaningful exit code (non-zero on rate limit / auth failure),
5. a way to reach the bridge: MCP tools, or `curl` to `http://127.0.0.1:<bridge.port>`.

Session continuation is optional; the loop works stateless with a handoff file
(`harnesses/memory_learnings/learnings/patterns.md`).

The templates the loop runs are in `config.example.yaml` → `backends:` (canonical). Routing
(priority order, per-combo exhaustion, task classes) is sketched in `backends.example.yaml`.
Template variables: `{model}`, `{prompt}` (already shell-quoted), `{workspace}`.

Flags below were checked against `--help` of: Claude Code 2.1.327, codex-cli 0.104.0,
Gemini CLI 0.29.5, Kimi Code 2.0.2, Cursor Agent 2026.07.23, Amazon Q 1.19.7 (Nov 2026). CLIs
change flags often; re-run `--help` after upgrades.

## Quick reference

| CLI | first | continue | MCP config | Continuation scope |
|---|---|---|---|---|
| Claude Code | `claude --print --dangerously-skip-permissions --model {model} -p {prompt}` | add `--continue` | `.mcp.json` (project), `claude mcp add -s user` (→ `~/.claude.json`), or `--mcp-config file.json` | most recent session **in the cwd**; `--resume <id>` for a specific one |
| Codex | `codex exec --full-auto --skip-git-repo-check --model {model} -C {workspace} {prompt}` | `codex exec resume --last ... {prompt}` | `~/.codex/config.toml` `[mcp_servers.<name>]`, or `codex mcp add` | `--last` = newest session **in the cwd** (`--all` disables the filter); `resume` has no `-C`, so cd first |
| Gemini CLI | `gemini --yolo -m {model} -p {prompt}` | add `--resume latest` | `.gemini/settings.json` (project) or `~/.gemini/settings.json` → `mcpServers`; `gemini mcp add [-s user]` | per project dir; `--list-sessions` shows them |
| Kimi Code | `kimi --auto -m {model} -p {prompt}` | add `-c` | `~/.kimi-code/mcp.json` (user), `<cwd>/.kimi-code/mcp.json`, and it also reads a project-root `.mcp.json` | `-c` = previous session **for the working directory**; `-S <id>` for a specific one |
| Cursor Agent | `cursor-agent -p --force --approve-mcps --trust --model {model} --workspace {workspace} {prompt}` | add `--continue` | `.cursor/mcp.json` (project), `~/.cursor/mcp.json` | previous session; `--resume <chatId>` |
| Amazon Q | `q chat --no-interactive --trust-all-tools {prompt}` | add `--resume` | `~/.aws/amazonq/mcp.json` | per directory |

Other CLIs (opencode, aider, goose, ...) fit if they meet the five requirements above. Add a
`backends:` entry and test `first` by hand in the workspace before pointing the loop at it.

## Attaching the Telegram MCP server

Same server for every CLI; only the config file differs. Use `--directory` so `-m core...`
resolves no matter where the CLI starts it. The server reads the bridge port from
`config.yaml` and `BRIDGE_TOKEN` from `.env` itself; don't put either in the CLI config.

```json
{
  "mcpServers": {
    "telegram": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/rro-harness", "python", "-m", "core.mcp_server"]
    }
  }
}
```

That JSON shape works as `.mcp.json` (Claude Code, and Kimi reads it too), `.cursor/mcp.json`,
`~/.kimi-code/mcp.json`, the `mcpServers` key of `.gemini/settings.json`, and `~/.aws/amazonq/mcp.json`.
Codex uses TOML:

```toml
# ~/.codex/config.toml
[mcp_servers.telegram]
command = "uv"
args = ["run", "--directory", "/path/to/rro-harness", "python", "-m", "core.mcp_server"]
```

Or by command: `claude mcp add telegram -- uv run --directory ... python -m core.mcp_server`,
`codex mcp add telegram -- uv run ...`, `gemini mcp add -s user telegram uv run ...`.

### No MCP: curl fallback

Older CLIs (Kimi CLI before 2.0, early Gemini CLI) had no MCP. Put this in their briefing;
it is also the fallback when an MCP server fails to start:

```markdown
You have no Telegram tools. Send progress with:
  bash /path/to/rro-harness/core/notify.sh "[<role> | <project>] <text>"
Never read or answer user messages; the manager does that.
```

`notify.sh` adds the bridge's bearer token from `.env`. In shell wrappers use `rroh_notify`
from `core/lib.sh`, which builds the JSON safely and does the same.

## Per-CLI notes

**Claude Code.** `--print` with `--dangerously-skip-permissions`. `--continue` picks the
latest session in the current directory, so run the loop from `workspace`. On a 5h/weekly
limit it prints "You've hit your limit ... resets <time>" and exits non-zero; parse the reset
time into `exhausted_until` instead of a flat cooldown. Auth failures mention `/login`.
`--output-format stream-json` gives tool events if you want to log them.

**Codex.** `--full-auto` = `workspace-write` sandbox, which **blocks network by default**:
the curl fallback to the bridge fails inside it. Either use MCP (servers run outside the
sandbox), add `-c sandbox_workspace_write.network_access=true`, or use
`--dangerously-bypass-approvals-and-sandbox` on a box that is already isolated. `exec resume`
accepts neither `-C` nor `-s`; it inherits the session's settings and filters `--last` by cwd.
`--skip-git-repo-check` is needed when the workspace isn't a git repo. `-o FILE` writes just
the final message, cleaner than scraping stdout. Errors: `429`, `insufficient_quota`, and
"not authenticated" (run `codex login` or set `OPENAI_API_KEY`).

**Gemini CLI.** `-p` is headless; a positional prompt starts interactive mode and hangs the
loop. `--yolo` (or `--approval-mode yolo`) approves tools. Quota errors say
`RESOURCE_EXHAUSTED` / 429; free-tier quotas reset quickly, so keep the cooldown short (60 s).
Auth via `GEMINI_API_KEY` or a Google login.

**Kimi Code (2.x).** Use `--auto`, not `--yolo`: in 2.x `--yolo` means "ask when needed" and
still stops on risky actions, which a headless run can't answer. `-c` is a boolean flag, so
the continue form is `-c -p {prompt}` (1.x took `-c {prompt}`). Membership login, no API
key (`kimi login`). Output includes thinking text; take the reply from the end or use
`--output-format stream-json`. Binary lives at `~/.kimi-code/bin/kimi`; put it on PATH or
use the absolute path in `backends:`. The production setup ran Kimi with no MCP (1.x) and the
curl fallback, and treated it as fire-and-forget only (no resume).

**Cursor Agent.** `-p` plus `--force` (alias `--yolo`), `--approve-mcps` (otherwise MCP
servers wait for approval), `--trust` (otherwise the workspace-trust prompt blocks). Usage
limits are per model family: hitting Opus doesn't exhaust Sonnet, hence per-combo exhaustion.
Errors include "hit your usage limit", "Spend Limit".

**Amazon Q.** `--no-interactive --trust-all-tools`. Throttling says "throttl..." / 429.

## Routing and exhaustion

See `backends.example.yaml`. Three rules came out of production incidents:

- **Exhaust per combo, not per backend.** One model's limit used to take out the whole
  backend, even though other models on it were still usable. Key state by `backend:model`.
- **Group models that share a pool** (`families`). Otherwise the router burns a retry on a
  sibling model that fails the same way.
- **Only scan output for rate-limit patterns when the exit code is non-zero.** The router
  once marked a healthy backend exhausted because the agent's own reply *mentioned* being
  rate-limited. Exit 0 → success, never scan. Non-zero → the output is the CLI's error
  message, so the regexes are safe.

## Failure modes
- **Prompt as positional argument started an interactive session** and the loop hung
  until timeout (Gemini, Claude without `-p`). Fix: always the explicit headless flag, and
  `agent_timeout_s` in `manager:`.
- **`--continue` resumed the wrong session.** Every CLI above scopes "latest" to the
  current directory, and a subagent run in the same directory became "latest". Fix: run the
  manager from its own `workspace`, subagents from their repo; or go stateless + handoff.
- **Long inline prompts failed.** Over ~2 KB inline, task completion dropped from 10/10 to
  1/14 (Claude). Fix: pointer prompt
  (`manager.pointer_threshold`): write the prompt to a file and pass "Read <path>".
- **Subagents answered the user directly**, racing the manager. Fix: briefings say
  send-only; the curl snippet above only posts.
- **MCP tools missing at runtime** (server failed to start, or Cursor without
  `--approve-mcps`). Preventive: approval flags in the template, and the briefing tells the
  agent to fall back to curl if `send_message` is not available.
- **Nested CLI calls deadlocked.** An agent that shells out to `claude --print` from inside
  a Claude session hung. Don't route a subagent's own work back through the CLI.
