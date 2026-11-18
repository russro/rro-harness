# Memory: learnings/

**Problem.** Every agent invocation starts from zero. Without a written memory the manager
re-learns the same gotchas (git push hangs, tmux scrollback looks like a crash) and repeats the
same mistakes the user already corrected.

**Pattern.** File-based institutional memory in the manager's workspace:

```
learnings/
  INDEX.md              generated, one line per topic, loaded on every invocation (~1-2 KB)
  agent_management.md   topic files: read only when the task touches them
  infrastructure.md
  ...
```

The index is cheap enough to load every turn; topic files are pulled on demand. A protocol
(`SELF_IMPROVEMENT.md`) tells agents when to write and where. `build_index.py` regenerates
INDEX.md from each topic file's header, so the index can't drift from the files.

## Files
| File | Purpose |
|---|---|
| `SELF_IMPROVEMENT.md` | The protocol agents follow: when to write, which file, entry format, what not to write |
| `build_index.py` | Rebuild `INDEX.md` from topic headers; `--check` exits 1 if stale (pre-commit / CI) |
| `learnings/` | Example topic files (agent management, infra gotchas, patterns, efficiency, preferences) |

## Setup

`config.example.yaml`, section `memory_learnings`:

| Key | Meaning |
|---|---|
| `dir` | learnings directory, normally `<workspace>/learnings` |
| `stale_after_days` | mark topics whose `updated:` is older than this with "stale?" (0 = off) |
| `index_max_bytes` | warn when INDEX.md grows past this; it is in every prompt |

```bash
cp -r harnesses/memory_learnings/learnings ~/my-workspace/learnings   # start from the examples
uv run python harnesses/memory_learnings/build_index.py               # rewrite INDEX.md
uv run python harnesses/memory_learnings/build_index.py --check       # CI / pre-commit
```

The manager loop should inline `learnings/INDEX.md` into each prompt (or the workspace
CLAUDE.md should say "read learnings/INDEX.md first"). Text between `<!-- pinned:start -->`
and `<!-- pinned:end -->` in INDEX.md survives rebuilds; use it for hand-written cross
references (e.g. "frozen numbers for my-project: docs/GROUND_TRUTH.md").

## Prompt snippets

In the workspace CLAUDE.md / AGENTS.md:

```markdown
## Memory
- Read `learnings/INDEX.md` at the start of every invocation. Open a topic file only when
  the task touches it.
- When you hit a gotcha, get a result that changes a decision, or the user corrects you,
  write it to the matching topic file right away. Follow
  harnesses/memory_learnings/SELF_IMPROVEMENT.md. Then run build_index.py.
- Handoff (`<state_dir>/handoff.md`) is for the next invocation only; learnings are for
  next week.
```

In subagent briefings:

```markdown
End your final report with a `LEARNINGS:` block of 0-3 bullets: things a fresh agent would
get wrong without being told. Do not edit learnings/ yourself.
```

End-of-turn checklist (manager prompt nudge):

```
Before finishing: learnings updated for anything new? INDEX.md rebuilt? handoff written?
```

## Failure modes
- **One LEARNINGS.md grew until nobody read it.** Everything went in one file; past a few
  hundred lines agents skimmed or skipped it. Fix: split into topic files behind a small
  index (done 2026-04-06 in the production setup), topic files loaded on demand.
- **Index drifted from the files.** A topic file was added but INDEX.md not updated, so no
  agent ever opened it; the user noticed missing entries more than once. The production
  setup fixed this by hand. Here INDEX.md is generated from headers and `--check` fails CI
  when it is stale *(new in this port, not run in production)*.
- **Index entries grew into paragraphs.** Agents appended "**new finding (date)**" to the
  index line instead of the topic file. Fix: summaries are clipped at 140 chars, the build
  warns past `index_max_bytes`, and the protocol says edit the topic file.
- **Memory went stale during the busiest stretch.** The current-state file was two days out
  of date exactly when the most work happened, because updating it was a session-end chore
  and sessions never cleanly ended. Fix: write immediately on the trigger events; the
  end-of-block review only cleans up. `stale_after_days` flags topics nobody has touched.
- **Session diary in learnings** *(the fix is new in this port, not run in production)*. A
  dated "what I did" log is what handoffs and changelogs are for; in learnings no future
  agent needs it. The protocol here splits handoff / changelog / learnings and applies the
  "would a fresh agent get this wrong?" test.
- **Unrelated entries in the wrong topic.** GPU/inference notes accumulated in
  `infrastructure.md` because it was the closest match. Fix: create a new topic once three or
  more entries share a theme; the index makes new topics visible immediately.
- **Many writers, one file.** Concurrent agents editing the same file produced conflicts
  elsewhere in the production setup, and learnings/ would be the most contended file. Fix
  (preventive): subagents report `LEARNINGS:` bullets; only the manager edits learnings/.
