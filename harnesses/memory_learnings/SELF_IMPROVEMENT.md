# Self-improvement protocol

Agents read this once; CLAUDE.md / AGENTS.md links to it. It decides when an agent writes
down what it learned, and where.

## Where things go

| What | File | Lifetime |
|---|---|---|
| Lesson a fresh agent should know next week (gotcha, measured result, preference, rule) | `learnings/<topic>.md` | until proven wrong |
| One-line pointer to each topic file | `learnings/INDEX.md` (generated, loaded every turn) | rebuilt from headers |
| What I was doing, what is pending, which agents are running | `<state_dir>/handoff.md` (under 10 lines) | overwritten every invocation |
| What happened in this session | `changelogs/<date>_<topic>.md` | permanent, never re-read by default |

Test: *would a fresh agent next week make a mistake without this?* Yes → learnings. Only
the next invocation needs it → handoff. Nobody needs it → changelog or nowhere.

## When to write

- **Immediately**, not at session end, when:
  - a bug or gotcha cost real time (record symptom, cause, fix);
  - an experiment finishes with a number that changes a decision;
  - a deployment pattern works or fails in a way worth repeating or avoiding;
  - the user corrects you or states a preference ("don't do X", "always Y").
- **At the end of a work block** (user says goodnight / wrapping up, or before a long
  unattended deployment): review the session, fix entries today's work contradicted, delete
  anything proven wrong.

## How to write an entry

- Put it in the topic file that fits. No fit → create `learnings/<new_topic>.md` with the
  three header lines below. Don't create a topic for a single entry if an existing one is close.
- Lead with the rule in bold, then the evidence: numbers, dates, the command that broke.
  `- **Always timeout git push in agents.** The credential helper waits for a TTY and the agent hangs even after the push succeeded.`
- Update `> updated:` in the header, and `> summary:` if the file's scope changed.
- Rebuild the index: `uv run python harnesses/memory_learnings/build_index.py`.
- Check for a duplicate first (`grep -ri <keyword> learnings/`). Edit the existing entry
  instead of adding a near-copy.

Topic file header:

```markdown
# <Title>
> summary: <one line: what a fresh agent finds in here>
> updated: YYYY-MM-DD
```

## Don't write

- Session ephemera ("deployed the eval agent at 3pm"). That is handoff or changelog.
- Unverified hypotheses. Write it once you have seen it happen.
- Things every agent already knows ("read files before editing").
- Secrets, tokens, chat IDs.

## Subagents

Subagents don't edit `learnings/` directly; two agents appending to the same topic file
collide. They end their report with a `LEARNINGS:` block (0-3 bullets). The manager curates
those into topic files and rebuilds the index.
