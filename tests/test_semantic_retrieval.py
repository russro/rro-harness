from optional.semantic_retrieval.semantic import HashEmbedder, Index, build, chunk_markdown, format_hits


def write(p, text):
    p.write_text(text)
    return p


def test_chunk_by_heading():
    chunks = chunk_markdown("intro\n# GPU\n- oom on reindex\n## Backup\n- restic shrink guard", "f.md")
    assert [(c["heading"], c["text"]) for c in chunks] == [
        ("", "intro"), ("GPU", "- oom on reindex"), ("Backup", "- restic shrink guard")]


def test_index_query_and_incremental(tmp_path):
    emb = HashEmbedder()
    a = write(tmp_path / "a.md", "# GPU\nvllm tensor parallel deadlock nccl\n")
    b = write(tmp_path / "b.md", "# Backup\nrestic snapshot shrink guard bucket\n")
    idx = build(Index.empty(), [a, b], emb)
    idx.save(tmp_path / "i.npz")
    idx = Index.load(tmp_path / "i.npz")
    top = idx.search(emb.embed(["restic shrink"])[0], 1)[0]
    assert top[1]["heading"] == "Backup"

    write(b, "# Backup\nrestic snapshot\n# Cron\nnightly at 2am\n")
    idx2 = build(idx, [a, b], emb)
    assert sorted(m["heading"] for m in idx2.meta) == ["Backup", "Cron", "GPU"]
    idx3 = build(idx2, [a], emb)  # b deleted
    assert [m["heading"] for m in idx3.meta] == ["GPU"]
    assert idx3.vectors.shape[0] == 1


def test_format_hits_threshold():
    assert format_hits([(0.1, {"source": "x.md", "heading": "h", "text": "t"})]) == ""
    assert "x.md § h" in format_hits([(0.9, {"source": "x.md", "heading": "h", "text": "t"})])
