# Source mapping (claim provenance)

**Problem.** Agents write numbers into papers, slides and reports. Weeks later nobody can say
which script, which data file and which version of the code produced "accuracy 0.694", and
an agent asked to "update Table 1" regenerates it with a different script. Reviewers ask; you
can't answer.

**Pattern.** A small bidirectional map in `data/source_map/<project>.yaml`. Each entry links
one output (metric, figure, table, claim, citation) to its sources and to every place it is
cited:

```
data/preds.csv ─┐                    ┌─> paper/draft.md:L5
                ├─> metric_val_acc ──┤
scripts/eval.py ┘   (0.850 @ a1b2c3) └─> slides/talk.md:slide4
```

- Backward: number / figure → script + data + commit (`query 0.850`).
- Forward: script or data file → everything it produced (`query --script scripts/eval.py`),
  so you know what to re-check after changing it.
- `validate` checks that the files exist, the commit exists, and the value is still on the
  cited line. `orphans` finds numbers in a document that no entry claims.

## Files
| File | Purpose |
|---|---|
| `source_map.py` | CLI + library: `add`, `query`, `validate`, `orphans`, `graph` |
| `example/project/` | Toy project: eval script, data, figure, draft with one unmapped number |
| `example/source_map/my-project.yaml` | Its source map (5 entries, one of each kind) |

## Setup

`config.example.yaml`, section `source_mapping`: `dir` (where map files live) and
`stale_after_days` (verified entries older than this get a warning).

```bash
S="uv run python harnesses/source_mapping/source_map.py"
D="--dir harnesses/source_mapping/example/source_map"
$S $D validate
$S $D orphans --doc paper/draft.md --scripts 'scripts/*.py' --artifacts 'figures/*'
$S $D query --script scripts/eval.py
$S $D graph | dot -Tsvg > source_map.svg
```

Point `dir` at a tracked path in your project (e.g. `~/projects/my-project/data/source_map`);
this repo's own `data/` is gitignored, and a source map is only useful if it is committed with
the writeup.

The example validates with 0 errors and 5 warnings: it records no commits (it lives inside
this repo, so there is no project commit to point at) and two entries are unverified on purpose.
`orphans` reports `0.97` on draft line 10 and the unused `scratch_explore.py`.

## Schema

```yaml
root: ~/projects/my-project      # entry paths are relative to this
entries:                         # keep last: `add` appends to it
- id: metric_val_acc             # unique across all map files; short, prefix by type
  type: metric                   # metric | figure | table | claim | citation
  value: "0.850"                 # as written in the doc (string)
  match: "0.850"                 # optional: text expected on cited lines (default: first number in value)
  description: Held-out accuracy (20 examples)
  source_script: scripts/eval.py
  command: uv run python scripts/eval.py --split val
  source_data: [data/preds.csv]
  output_artifacts: []           # figures/tables: the files written
  commit: a1b2c3d...             # HEAD of root when it was produced (add records it)
  dirty: true                    # set by add if the script had uncommitted changes
  referenced_in: [paper/draft.md:L5, slides/talk.md#results]
  evidence: []                   # claims: ids of metrics/citations backing it
  external_source: {}            # citations: authors, year, title, doi
  verified: true
  last_verified: '2026-11-18'
  # set during audits:
  resolution_needed: script_deleted | data_missing | no_source_found | value_mismatch
  confidence: high | ambiguous | low
  prior_value: "0.841"
  alternative_sources: [scripts/old_eval.py]
```

Required per type: metric `value, source_script`; figure/table `source_script,
output_artifacts`; claim `evidence`; citation `external_source`.

## Prompt snippets

Workspace AGENTS.md / briefing for any agent that writes results:

```markdown
## Source map
- Before you put a number or figure in a doc, look it up:
  `source_map.py query <number-or-id>`. If it is not mapped, find the script that produces it,
  run it, and add an entry (`source_map.py add ... --ref <doc>:L<line>`). Never retype a number
  from memory or from another doc.
- Commit the script before producing a number you will cite; `add` records HEAD and marks
  the entry `dirty` otherwise.
- After changing a script or data file, run `source_map.py query --script <path>` and
  re-check every output listed.
- Before handing a writeup back: `source_map.py validate` and
  `source_map.py orphans --doc <doc>`. Unmapped numbers either get an entry or a
  `<!-- nosource -->` comment saying why (e.g. a number quoted from a cited paper).
```

Audit briefing (the production setup ran this as a three-phase job: forward pass from
scripts, backward pass from the manuscript, then reconcile):

```markdown
Build the source map for my-project. Phase 1: for each script in scripts/, list what it
writes and add entries. Phase 2: for each number in paper/main.md, find its entry or the script
that produces it. Phase 3: reconcile, then run validate and orphans. Resolve what you can;
mark the rest verified: false with resolution_needed. Don't guess a source.
```

## Failure modes
- **Value drift.** A re-run gives a different value than the one already in the draft, and
  nothing connects the two. Fix: `validate` checks the
  value is still on each `path:L<n>` it is cited at; on mismatch re-run, set `prior_value`, and
  tell the user if the number is in something already submitted.
- **"Which version of the script?"** Entries pointed at `scripts/x.py`, but the script had
  been edited since. Fix: `commit` recorded automatically by `add`, `dirty: true` when the
  script had uncommitted edits, and `validate` errors on commits that no longer exist
  (rebased or force-pushed away).
- **Auto-generated ids nobody could type.** The backward pass derived ids from descriptions
  (`metric_ms_unique_items_in_benchmark_dataset_after_fi`-style, 50-char slugs); 28 had to be
  renamed in a cleanup pass. Fix: the protocol asks for short ids (≤30 chars, type prefix);
  `add` takes an explicit `--id`.
- **Reconciliation found 28 numbers in the manuscript with no entry**, and one figure entry
  pointing at an output file that had been renamed. Fix: `orphans --doc` lists unmapped
  numbers before review instead of after; `validate` catches renamed outputs.
- **Two scripts could produce the same table.** Fix: pick the one that last wrote the output
  (`git log -- <output>`), list the other under `alternative_sources`, set
  `confidence: ambiguous` until someone confirms.
- **Comment loss.** Load-and-dump of the YAML drops the hand-written comments that group
  entries by slide; the production cleanup script switched to text edits for this reason. Fix: `add` appends text; it never re-serializes
  the file. Keep `entries:` as the last key.
- **Figure-only entries rot silently.** Nothing checks a figure's content. `validate`
  checks that the paths in the entry and its `referenced_in` files exist (plus, where an
  entry gives a value and a line, that the value is still on that line). It does not check
  that the document still embeds the figure. Regenerate and eyeball when its script's
  forward query shows it.

`orphans --doc` only checks decimals, percents and comma-grouped numbers; plain integers
(years, section numbers, counts like "n = 20") are skipped to keep noise down. Map important
integers with an explicit `match:`.
