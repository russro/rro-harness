# Conventions

How modules in this repo are laid out. Follow it when adding a harness.

## Layout

```
core/                     bridge, MCP server, manager loop, watchdog (the minimum to run)
engine/                   queue on disk, workers, sessions for any ChatApp and Agent. No names of apps or agents in it
agents/  chat/            one class per agent CLI and per chat app; what differs is said in `can` and class attributes
core/config.py            config loader: config.yaml → falls back to config.example.yaml
core/lib.sh               shell helpers: RROH_* vars, rroh_log, rroh_send/rroh_notify (bridge token), rroh_tmux_new
core/notify.sh            one-line Telegram send for scripts and agents without MCP
core/log.py               loguru setup: core.log.setup("component") → logs/component.log
harnesses/<name>/         one pattern per directory, snake_case name
  README.md               problem, pattern, prompt snippets, failure modes + fixes
  <code>                  smallest version that works
optional/<name>/          off by default
adapters/                 notes for running the loop on other agent CLIs
tests/test_<name>.py      pytest, synthetic fixtures only, no network. Agents run them from inside their own bot:
                          take its settings out of the environment (tests/conftest.py), or they change the result
```

## Harness README template

```markdown
# <Name>

**Problem.** One or two sentences: what broke or kept costing time.

**Pattern.** How the harness fixes it. A small diagram if it helps.

## Files
| File | Purpose |

## Setup
Config keys it reads (`config.example.yaml` section), env vars, cron/tmux lines.

## Prompt snippets
The exact text we put in briefings / AGENTS.md / nudges, in fenced blocks.

## Failure modes
- **Symptom.** Cause. Fix (what the code or prompt now does).
```

Keep it short. No marketing, no "robust/seamless/leverage".

## Code

- Python always uses `uv` (`uv run`, `uv add`, `uv sync`) — never raw `python`, `python3`, or `pip` (exception: pinned GPU nodes use `.venv/bin/python`, see `harnesses/deploy_agent/README.md`). Logging via `core.log.setup(...)` (loguru), never `print` for
  operational output (CLI result output on stdout is fine).
- Bash scripts: `set -u` (not `-e`) for daemons; source `core/lib.sh` for config and notify.
- Every host, path, bot handle, chat ID and threshold comes from `config.yaml` / `.env`.
  Add new keys to `config.example.yaml` under the module's own section.
- Placeholders: `my-project`, `gpu-node-1`, `@your_bot`, `user@gpu-node-1`, `~/projects`.
- No data in `/tmp`. Runtime state goes under `state_dir`, outputs under `data/`.

## Before every commit

```bash
uv run pytest -q
bash scripts/scrub_check.sh
```

`scrub_check.sh` greps for tokens, chat IDs, emails, home paths, plus every regex in your local
`scripts/scrub_denylist.txt` (gitignored; start from the `.example`), then runs gitleaks.
