# Semantic retrieval (optional, off by default)

**Problem.** `learnings/INDEX.md` is loaded every session, but the topic files behind it grow
past what an agent will read. A note that would have prevented a mistake sits in a file nobody
opened.

**Pattern.** Embed the learnings/memory files into a small local index. On the first message of
each session window, the manager loop embeds the incoming messages, pulls the top-k chunks, and
appends them to the context as "Possibly relevant notes". Everything runs locally.

```
learnings/*.md ──index──▶ data/semantic/index.npz  (numpy matrix + JSON metadata)
                                   │
new Telegram messages ──inject──▶  top-k chunks ──▶ manager prompt context
```

## Files
| File | Purpose |
|---|---|
| `semantic.py` | chunker, pluggable embedders, flat index, `index` / `query` / `inject` CLI |
| `tests/test_semantic_retrieval.py` | chunking, incremental rebuild, deletion, query |

## Setup
```bash
uv sync --extra semantic                     # numpy + sentence-transformers
# config.yaml
semantic_retrieval:
  enabled: true
  backend: sentence-transformers             # or ollama, or hash (no model)
  model: sentence-transformers/all-MiniLM-L6-v2
  sources: [learnings/*.md, docs/**/*.md]
uv run --extra semantic python -m optional.semantic_retrieval.semantic index
uv run --extra semantic python -m optional.semantic_retrieval.semantic query "restic shrink guard"
```
Re-run `index` from cron or after the push protocol; it re-embeds only files whose content hash
changed. Delete the `.npz` when you switch backend or model (vector dimensions change).

To add a backend, write a class with `embed(list[str]) -> np.ndarray` (rows L2-normalised) and
add it to `BACKENDS`.

## Why this shape
An earlier version of this layer used a memory library on top of a vector DB with an LLM
extraction step. It was turned off after these incidents:

- **Reindex OOM.** Two reindexes triggered after manager invocations (one from the primary loop,
  one from the backup loop) reached 63 GB and 58 GB RSS on a 124 GB box and caused a global OOM
  three times in one day. Here: chunks are embedded in batches of 64, the index refuses to grow
  past `MAX_CHUNKS`, and indexing is never triggered from the loop itself.
- **Embedded vector DB lock.** Embedded mode takes an exclusive lock on its storage directory.
  Three processes needed it (background reindex, a cron reindex, the per-message query), which
  produced about a thousand logged lock failures. The delete-stale-vectors step was the one that
  usually lost, so the collection grew to 2.8 GB of stale vectors. Here: a single `.npz`, written
  to a temp file and swapped in with `os.replace`; readers never lock.
- **Orphaned workers past their deadline.** `timeout 120 uv run python ...` signals `uv`, not the
  Python child, which kept running. The loop now starts `inject` in its own process group and
  kills the group on timeout (`core/manager_loop.py: semantic_context`).
- **Query latency on every message.** Retrieval runs only on the first message of a session
  window; later messages in the window already have the context.

## Failure modes
- **Irrelevant hits padding the prompt.** `format_hits` drops scores under 0.2 and caps text at
  300 chars per hit. Tune `top_k` down before tuning the threshold.
- **Hash backend returns keyword matches only.** Expected. It exists for tests and for machines
  without a model; switch to a real embedder for paraphrase matching.
