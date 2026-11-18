# Usage gate

**Problem.** Cron'd autonomous loops (supervisors, sweeps, nightly reviews) keep spending the plan's 5-hour and 7-day usage windows even when the human needs that budget for interactive work. Once the window is gone, the interactive session is rate-limited too.

**Pattern.** Every autonomous loop asks the gate before each tick. The gate reads plan usage through a pluggable source, caches it, and says run or pause.

```
cron tick ─► usage_gate.sh ─► usage_reader.py check ─► cache (state/usage_cache.json, TTL)
                │                                         └─ miss ─► source.read()
                │                                                    ├─ claude   (OAuth usage endpoint)
                │                                                    ├─ command  (any CLI, prints JSON)
                │                                                    └─ file     (JSON kept fresh elsewhere)
                └─ exit 0 = run, exit 1 = paused (+ one Telegram note on each flip)
```

## Files
| File | Purpose |
|---|---|
| `usage_reader.py` | `Usage` model, Claude payload parser, `ClaudeOAuthSource`, `JsonSource` (command / file), `CachedReader`, `decide()`, CLI (`show`, `json`, `check`) |
| `usage_gate.sh` | Gate for shell loops: exit 0/1, reason on stdout, notify on pause/clear transitions only |

## Setup
Config (`usage_gate:` in `config.example.yaml`):

| Key | Meaning |
|---|---|
| `pause_at_pct` | pause when the 5h or 7d window is at or above this (`--pct` overrides per loop). The original had separate 5h and 7d caps; one threshold for both is *(new in this port, not run in production)* |
| `cache_ttl_s` | how long a reading is reused; the Claude endpoint returns 429 if polled hard |
| `source` | `claude`, `command` or `file` |
| `command` / `file` | used by the `command` / `file` sources |
| `fail_open` | what to do when usage has never been readable: run (`true`) or pause |

Use in a loop:

```bash
"$RROH_ROOT/harnesses/usage_gate/usage_gate.sh" --pct 80 || exit 0   # low-priority loop pauses earlier
```

Give heavy, low-priority loops a lower `--pct` than the default so they stop first and leave headroom for the important ones. The production setup ran per-loop 7d caps this way.

**Other CLIs.** Write a script that prints
`{"five_hour_pct": 41, "seven_day_pct": 63, "five_hour_resets": "...", "seven_day_resets": "..."}`
(either field may be `null`) and set `source: command`, `command: python my_usage.py`. To add a native source, implement the `UsageSource` protocol: a `name` attribute and `read() -> Usage`.

`claude` reads `~/.claude/.credentials.json` and calls the same undocumented OAuth usage endpoint Claude Code's `/usage` uses. It can change shape without notice (see failure modes).

## Prompt snippets
For the agent that monitors loop health (a supervisor-of-supervisors or the manager):

```
A "paused: 7d usage NN% >= MM%" line in a loop's log is the usage gate, not a stuck loop.
Do not restart or alert on it. It clears itself when the window resets.
```

## Failure modes
- **5h usage silently disappeared from the gate.** On 2026-10-31 the endpoint started returning `five_hour: null`; the session window moved into a new `limits` list (`kind: weekly_all` for 7d, per-model `weekly_scoped` entries, a non-weekly kind for the session). The gate saw no 5h number and only enforced 7d; the chat header showed `5h:?`. Fix: `parse_claude` reads `limits` first and falls back to the legacy fields per window. `test_parse_limits_list_wins_over_null_and_stale_legacy` pins the exact shape.
- **Per-model weekly cap read as the 5h window (latent bug).** One early parser picked the first `limits` entry whose `group` was not `weekly`. A `weekly_scoped` entry without a `group` field would pass that test and a 97% Sonnet weekly cap would pause everything as "5h 97%". Fix: an entry counts as 5h only if neither `kind` nor `group` mentions weekly.
- **429s from the usage endpoint.** The endpoint rate-limits when polled hard, and several loops on 15-minute ticks plus the chat header all read it. Fix: one shared cache file with a 30 min TTL; on a failed fetch the last good value is used and marked `(stale)`.
- **Ops supervisor flagged gated loops as stuck.** The health check looked for a recent "launching tick" log line, and a paused loop has none. Fix: the snippet above, and the gate writes a distinct `paused:` line.
- **Notification spam (design).** The production gate only logged `skip:` lines; adding Telegram naively would send one message per loop per tick. Fix: `usage_gate.sh` notifies only when `state/usage_gate.paused` is created or removed (atomic `noclobber` create, so concurrent loops send one message).
- **Reader crash blocking all work (design).** A parser bug or bad config should not stop every loop. Fix: any exit code other than 0/1 from the reader is logged and treated as "run". Set `fail_open: false` if you prefer to stop when usage is unknown.
