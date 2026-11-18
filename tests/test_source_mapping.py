import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml

from harnesses.source_mapping import source_map as sm

EXAMPLE = Path(__file__).resolve().parents[1] / "harnesses/source_mapping/example"
HAS_GIT = shutil.which("git") is not None


@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "proj"
    (root / "scripts").mkdir(parents=True)
    (root / "data").mkdir()
    (root / "paper").mkdir()
    (root / "scripts/eval.py").write_text("print(0.91)\n")
    (root / "scripts/unused.py").write_text("pass\n")
    (root / "data/x.csv").write_text("a\n1\n")
    (root / "paper/draft.md").write_text("# Results\nAccuracy was 0.91 overall.\nRecall hit 77.5% too.\n")
    return root


def _map(tmp_path, root, entries):
    d = tmp_path / "maps"
    d.mkdir(exist_ok=True)
    (d / "p.yaml").write_text(yaml.safe_dump({"root": str(root), "entries": entries}, sort_keys=False))
    return sm.load_all(d)


def _metric(**kw):
    e = {"id": "m_acc", "type": "metric", "value": "0.91", "source_script": "scripts/eval.py",
         "source_data": ["data/x.csv"], "referenced_in": ["paper/draft.md:L2"], "commit": "abc",
         "verified": True, "last_verified": "2026-11-01"}
    e.update(kw)
    return e


def test_validate_clean(tmp_path, proj):
    rep = sm.validate(_map(tmp_path, proj, [_metric()]), today=date(2026, 11, 2), check_git=False)
    assert rep.errors == [] and rep.warnings == []


def test_validate_catches_moved_value_missing_file_dup_and_dangling(tmp_path, proj):
    entries = [
        _metric(referenced_in=["paper/draft.md:L3"]),           # value not on L3
        _metric(source_data=["data/gone.csv"]),                  # duplicate id + missing file
        {"id": "c1", "type": "claim", "evidence": ["m_nope"]},   # dangling evidence
        {"id": "x", "type": "metrik"},                           # bad type
    ]
    errs = "\n".join(sm.validate(_map(tmp_path, proj, entries), check_git=False).errors)
    assert "not found on paper/draft.md:L3" in errs
    assert "duplicate id" in errs and "data/gone.csv does not exist" in errs
    assert "'m_nope' is not an entry id" in errs and "metrik" in errs


def test_validate_warnings(tmp_path, proj):
    entries = [_metric(commit=None, last_verified="2026-01-01"), _metric(id="m2", verified=False, dirty=True)]
    warns = "\n".join(sm.validate(_map(tmp_path, proj, entries), today=date(2026, 11, 2), check_git=False).warnings)
    assert "no commit recorded" in warns and "days ago" in warns
    assert "not verified" in warns and "uncommitted code" in warns


def test_match_token():
    assert sm.match_token({"value": "0.694 ± 0.096"}) == "0.694"
    assert sm.match_token({"value": "1,234 trials"}) == "1,234"
    assert sm.match_token({"value": "3", "match": "3 errors"}) == "3 errors"
    assert sm.parse_ref("paper/a.md:L12") == ("paper/a.md", 12, None)
    assert sm.parse_ref("paper/a.md#results") == ("paper/a.md", None, "results")


def test_query_both_directions(tmp_path, proj):
    maps = _map(tmp_path, proj, [_metric(), {"id": "f1", "type": "figure", "source_script": "scripts/plot.py",
                                             "output_artifacts": ["fig.svg"], "referenced_in": ["paper/draft.md"]}])
    assert [h["id"] for h in sm.query(maps, "0.91")] == ["m_acc"]            # backward: number -> source
    assert [h["id"] for h in sm.query(maps, script="scripts/eval.py")] == ["m_acc"]  # forward: script -> outputs
    assert [h["id"] for h in sm.query(maps, script="scripts/*.py")] == ["m_acc", "f1"]
    assert {h["id"] for h in sm.query(maps, ref="paper/draft.md")} == {"m_acc", "f1"}
    assert sm.query(maps, data="x.csv")[0]["id"] == "m_acc"


def test_orphans(tmp_path, proj):
    maps = _map(tmp_path, proj, [_metric(), {"id": "m2", "type": "metric", "value": "5", "source_script": "scripts/eval.py"}])
    assert sm.orphan_numbers(proj / "paper/draft.md", maps) == [(3, "77.5%")]
    assert sm.orphan_files(maps, proj, "scripts/*.py", "source_script") == ["scripts/unused.py"]
    assert sm.unreferenced(maps) == ["p.yaml:m2"]
    (proj / "paper/draft.md").write_text("Recall hit 77.5% <!-- nosource -->\n```\n0.33\n```\n")
    assert sm.orphan_numbers(proj / "paper/draft.md", maps) == []


def test_add_creates_appends_and_rejects_dup(tmp_path):
    path = tmp_path / "maps/new.yaml"
    sm.add_entry(path, {"id": "a", "type": "metric", "value": "1.5"}, root="~/projects/my-project")
    sm.add_entry(path, {"id": "b", "type": "metric", "value": "2.5"})
    mf = sm.load_file(path)
    assert [e["id"] for e in mf.entries] == ["a", "b"]
    assert mf.root == Path("~/projects/my-project").expanduser()
    with pytest.raises(ValueError, match="already"):
        sm.add_entry(path, {"id": "a", "type": "metric"})
    path.write_text("entries:\n- id: z\n  type: metric\nroot: .\n")  # entries not last -> refuse, file untouched
    with pytest.raises(ValueError):
        sm.add_entry(path, {"id": "c", "type": "metric"})
    assert "id: c" not in path.read_text()


@pytest.mark.skipif(not HAS_GIT, reason="git not installed")
def test_cli_add_records_commit_and_validate_checks_it(tmp_path, proj):
    g = ["git", "-C", str(proj), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    subprocess.run([*g, "add", "-A"], check=True)
    subprocess.run([*g, "commit", "-qm", "init"], check=True)
    head = subprocess.run(["git", "-C", str(proj), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    d = tmp_path / "maps"
    rc = sm.main(["--dir", str(d), "add", "--map", "p", "--root", str(proj), "--id", "m_acc", "--type", "metric",
                  "--value", "0.91", "--script", "scripts/eval.py", "--data", "data/x.csv",
                  "--ref", "paper/draft.md:L2", "--verified"])
    assert rc == 0
    e = sm.load_file(d / "p.yaml").entries[0]
    assert e["commit"] == head and "dirty" not in e
    assert sm.main(["--dir", str(d), "validate", "--strict"]) == 0

    (proj / "scripts/eval.py").write_text("print(0.92)\n")  # uncommitted edit -> flagged dirty
    sm.main(["--dir", str(d), "add", "--map", "p", "--id", "m2", "--type", "metric", "--value", "0.91",
             "--script", "scripts/eval.py"])
    assert sm.load_file(d / "p.yaml").entries[1]["dirty"] is True

    text = (d / "p.yaml").read_text().replace(head, "dead" * 10)
    (d / "p.yaml").write_text(text)
    assert sm.main(["--dir", str(d), "validate"]) == 1  # unknown commit is an error


def test_shipped_example_validates():
    maps = sm.load_all(EXAMPLE / "source_map")
    rep = sm.validate(maps, today=date(2026, 11, 18), check_git=False)
    assert rep.errors == []
    assert sm.orphan_numbers(maps[0].root / "paper/draft.md", maps) == [(10, "0.97")]
