from datetime import date
from pathlib import Path

from harnesses.memory_learnings import build_index as bi

EXAMPLES = Path(__file__).resolve().parents[1] / "harnesses/memory_learnings/learnings"


def _topic(d: Path, name: str, body: str) -> Path:
    p = d / name
    p.write_text(body)
    return p


def test_parse_header(tmp_path):
    p = _topic(tmp_path, "ops.md", "# Ops\n> summary: shell gotchas\n> updated: 2026-01-02\n\n- x\n")
    t = bi.parse_topic(p)
    assert (t.title, t.summary, t.updated, t.problems) == ("Ops", "shell gotchas", date(2026, 1, 2), [])


def test_missing_header_falls_back(tmp_path):
    p = _topic(tmp_path, "misc_notes.md", "Some first paragraph.\n\nmore\n")
    t = bi.parse_topic(p)
    assert t.title == "misc notes"
    assert t.summary == "Some first paragraph."
    assert any("summary" in x for x in t.problems) and any("title" in x for x in t.problems)


def test_summary_clipped(tmp_path):
    p = _topic(tmp_path, "a.md", "# A\n> summary: " + "word " * 100 + "\n> updated: 2026-01-01\n")
    assert len(bi.parse_topic(p).summary) <= 140


def test_build_sorted_stale_and_pinned_kept(tmp_path):
    _topic(tmp_path, "b.md", "# B\n> summary: bee\n> updated: 2026-01-01\n")
    _topic(tmp_path, "a.md", "# A\n> summary: ay\n> updated: 2026-06-01\n")
    _topic(tmp_path, "_draft.md", "# Draft\n")  # underscore files are skipped
    (tmp_path / "INDEX.md").write_text(f"old\n{bi.PIN_START}\n- keep me\n{bi.PIN_END}\n")
    text, topics = bi.build(tmp_path, today=date(2026, 7, 1), stale_after_days=90)
    assert [t.path.name for t in topics] == ["a.md", "b.md"]
    assert text.index("[a.md]") < text.index("[b.md]")
    assert "(2026-01-01, stale?)" in text and "(2026-06-01)" in text
    assert "- keep me" in text and "Draft" not in text


def test_check_mode(tmp_path, monkeypatch):
    _topic(tmp_path, "a.md", "# A\n> summary: ay\n> updated: 2026-06-01\n")
    assert bi.main(["--dir", str(tmp_path), "--check"]) == 1  # no INDEX.md yet
    assert bi.main(["--dir", str(tmp_path)]) == 0
    assert bi.main(["--dir", str(tmp_path), "--check"]) == 0
    _topic(tmp_path, "new.md", "# New\n> summary: n\n> updated: 2026-06-02\n")
    assert bi.main(["--dir", str(tmp_path), "--check"]) == 1


def test_shipped_examples_index_is_current():
    assert bi.main(["--dir", str(EXAMPLES), "--check"]) == 0
    for p in EXAMPLES.glob("*.md"):
        if p.name != "INDEX.md":
            assert bi.parse_topic(p).problems == [], p.name
