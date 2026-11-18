"""Small local embedding index over learnings / memory files.

Off by default (semantic_retrieval.enabled). Flat numpy matrix + JSON metadata
in one .npz file: no vector DB server, no lock contention, bounded memory.

    uv run --extra semantic python -m optional.semantic_retrieval.semantic index
    uv run --extra semantic python -m optional.semantic_retrieval.semantic query "gpu oom on reindex"
    echo '[{"content": "why did the backup fail?"}]' | \
        uv run --extra semantic python -m optional.semantic_retrieval.semantic inject

Backends are pluggable: register a class with `embed(list[str]) -> np.ndarray`
in BACKENDS. "hash" needs nothing beyond numpy (good for tests and as a
keyword-ish fallback); "sentence-transformers" runs a local model; "ollama"
calls a local Ollama server.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from core import config
from core.log import setup as log_setup

log = log_setup("semantic")

MAX_CHUNKS = 20_000      # refuse to grow past this: the old vector store grew unbounded
MAX_CHUNK_CHARS = 1_500
BATCH = 64


# ---------------------------------------------------------------------------
# Embedding backends
# ---------------------------------------------------------------------------


class HashEmbedder:
    """Hashing-trick bag of words. Deterministic, dependency-free, weak but useful."""

    def __init__(self, dim: int = 512, **_):
        self.dim = dim

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            for tok in re.findall(r"[a-z0-9_]{2,}", t.lower()):
                h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(), "little")
                out[i, h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
        return _normalize(out)


class SentenceTransformerEmbedder:
    def __init__(self, model: str = "sentence-transformers/all-MiniLM-L6-v2", device: str = "cpu", **_):
        from sentence_transformers import SentenceTransformer  # optional extra

        self.model = SentenceTransformer(model, device=device)

    def embed(self, texts: list[str]) -> np.ndarray:
        return _normalize(self.model.encode(texts, batch_size=BATCH, convert_to_numpy=True).astype(np.float32))


class OllamaEmbedder:
    def __init__(self, model: str = "nomic-embed-text", url: str = "http://127.0.0.1:11434", **_):
        self.model, self.url = model, url.rstrip("/")

    def embed(self, texts: list[str]) -> np.ndarray:
        import httpx

        r = httpx.post(f"{self.url}/api/embed", json={"model": self.model, "input": texts}, timeout=120)
        r.raise_for_status()
        return _normalize(np.asarray(r.json()["embeddings"], dtype=np.float32))


BACKENDS = {"hash": HashEmbedder, "sentence-transformers": SentenceTransformerEmbedder, "ollama": OllamaEmbedder}


def _normalize(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(n == 0, 1, n)


def make_embedder(backend: str, **kw):
    if backend not in BACKENDS:
        raise SystemExit(f"unknown backend {backend!r}; choose from {sorted(BACKENDS)}")
    return BACKENDS[backend](**kw)


# ---------------------------------------------------------------------------
# Chunking + index
# ---------------------------------------------------------------------------


def chunk_markdown(text: str, source: str) -> list[dict]:
    """One chunk per heading section (and per bullet block if a section is long)."""
    chunks, heading, buf = [], "", []

    def flush():
        body = "\n".join(buf).strip()
        for start in range(0, len(body), MAX_CHUNK_CHARS):
            piece = body[start:start + MAX_CHUNK_CHARS].strip()
            if piece:
                chunks.append({"source": source, "heading": heading, "text": piece})
        buf.clear()

    for line in text.splitlines():
        if line.startswith("#"):
            flush()
            heading = line.lstrip("#").strip()
        else:
            buf.append(line)
    flush()
    return chunks


@dataclass
class Index:
    vectors: np.ndarray
    meta: list[dict]
    files: dict[str, str]  # path -> content hash, for incremental rebuilds

    @classmethod
    def empty(cls) -> "Index":
        return cls(np.zeros((0, 0), dtype=np.float32), [], {})

    @classmethod
    def load(cls, path: Path) -> "Index":
        if not path.exists():
            return cls.empty()
        with np.load(path, allow_pickle=False) as z:
            return cls(z["vectors"], json.loads(str(z["meta"])), json.loads(str(z["files"])))

    def save(self, path: Path) -> None:
        """Atomic replace, so a reader never sees a half-written index."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".partial.npz")
        np.savez(tmp, vectors=self.vectors, meta=json.dumps(self.meta), files=json.dumps(self.files))
        os.replace(tmp, path)

    def search(self, qvec: np.ndarray, k: int) -> list[tuple[float, dict]]:
        if not len(self.meta):
            return []
        scores = self.vectors @ qvec.reshape(-1)
        top = np.argsort(-scores)[:k]
        return [(float(scores[i]), self.meta[i]) for i in top]


def expand_sources(patterns: list[str]) -> list[Path]:
    files: set[Path] = set()
    for pat in patterns:
        files.update(Path(p) for p in glob.glob(str(config.resolve_path(pat)), recursive=True))
    return sorted(f for f in files if f.is_file())


def build(index: Index, files: list[Path], embedder) -> Index:
    """Re-embed only files whose content changed; drop chunks of deleted files."""
    hashes = {str(f): hashlib.sha1(f.read_bytes()).hexdigest() for f in files}
    keep = [i for i, m in enumerate(index.meta) if hashes.get(m["source"]) == index.files.get(m["source"])]
    changed = [f for f in files if index.files.get(str(f)) != hashes[str(f)]]
    new_chunks = [c for f in changed for c in chunk_markdown(f.read_text(errors="replace"), str(f))]
    total = len(keep) + len(new_chunks)
    if total > MAX_CHUNKS:
        raise SystemExit(f"{total} chunks > MAX_CHUNKS={MAX_CHUNKS}; narrow semantic_retrieval.sources")
    parts = [index.vectors[keep]] if keep else []
    for start in range(0, len(new_chunks), BATCH):
        batch = new_chunks[start:start + BATCH]
        parts.append(embedder.embed([f"{c['heading']}\n{c['text']}" for c in batch]))
    vectors = np.vstack(parts) if parts else np.zeros((0, 0), dtype=np.float32)
    log.info(f"index: {len(keep)} kept, {len(new_chunks)} new chunks from {len(changed)} changed files")
    return Index(vectors, [index.meta[i] for i in keep] + new_chunks, hashes)


def format_hits(hits: list[tuple[float, dict]], min_score: float = 0.2) -> str:
    lines = [f"- ({s:.2f}) {Path(m['source']).name} § {m['heading'] or '(top)'}: "
             f"{m['text'][:300].replace(chr(10), ' ')}" for s, m in hits if s >= min_score]
    return "## Possibly relevant notes (semantic search)\n" + "\n".join(lines) if lines else ""


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _settings() -> dict:
    s = config.get("semantic_retrieval", {}) or {}
    return {"backend": s.get("backend", "hash"), "model": s.get("model"),
            "index": config.resolve_path(s.get("index_path", "data/semantic/index.npz")),
            "sources": s.get("sources", ["learnings/*.md"]), "top_k": int(s.get("top_k", 5))}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["index", "query", "inject"])
    ap.add_argument("text", nargs="?", default="")
    ap.add_argument("--backend")
    args = ap.parse_args(argv)
    s = _settings()
    backend = args.backend or s["backend"]
    kw = {"model": s["model"]} if s["model"] and backend != "hash" else {}
    embedder = make_embedder(backend, **kw)

    if args.cmd == "index":
        idx = build(Index.load(s["index"]), expand_sources(s["sources"]), embedder)
        idx.save(s["index"])
        print(f"{len(idx.meta)} chunks → {s['index']}")
        return 0

    idx = Index.load(s["index"])
    if args.cmd == "query":
        query = args.text
    else:  # inject: JSON messages on stdin → markdown section on stdout (empty on any failure)
        try:
            msgs = json.load(sys.stdin)
            query = " ".join((m.get("content") or "")[:300] for m in msgs if not m.get("is_from_bot"))[:700]
        except Exception:
            return 0
    if not query.strip():
        return 0
    print(format_hits(idx.search(embedder.embed([query])[0], s["top_k"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
