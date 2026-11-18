"""Claim provenance: map every number / figure / claim in a writeup to the script, data and
commit that produced it, and back.

One YAML file per project under `source_mapping.dir` (default data/source_map/):

    root: ~/projects/my-project     # entry paths are relative to this
    entries:                        # keep `entries:` the LAST top-level key (add appends to it)
    - id: metric_val_acc
      type: metric                  # metric | figure | table | claim | citation
      value: "0.847"
      ...

    source_map.py add --map my-project --id metric_val_acc --type metric --value 0.847 \\
        --script scripts/eval.py --data data/preds.csv --ref paper/draft.md:L12
    source_map.py query 0.847                 # backward: number/id/text -> sources
    source_map.py query --script scripts/eval.py   # forward: script -> everything it produced
    source_map.py query --ref paper/draft.md  # everything a document cites
    source_map.py validate [--strict]         # files exist, ids unique, values on the cited lines, commits exist
    source_map.py orphans --doc paper/draft.md [--scripts 'scripts/*.py'] [--artifacts 'figures/*']
    source_map.py graph > map.dot             # Graphviz: script -> entry -> document
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import config  # noqa: E402
from core.log import setup  # noqa: E402

TYPES = {"metric", "figure", "table", "claim", "citation"}
REQUIRED = {
    "metric": ["value", "source_script"],
    "figure": ["source_script", "output_artifacts"],
    "table": ["source_script", "output_artifacts"],
    "claim": ["evidence"],
    "citation": ["external_source"],
}
LIST_FIELDS = ["source_data", "output_artifacts", "referenced_in", "evidence"]
NUMBER_RE = re.compile(r"(?<![\w.])(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d*\.\d+|\d+)%?(?![\w])")
REF_RE = re.compile(r"^(?P<path>[^:#]+?)(?::L(?P<line>\d+)|#(?P<anchor>.+))?$")
SKIP_MARK = "nosource"


@dataclass
class MapFile:
    path: Path
    root: Path
    entries: list[dict[str, Any]]


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --- loading -----------------------------------------------------------------


def map_dir() -> Path:
    return config.path("source_mapping.dir", "data/source_map")


def load_file(path: Path) -> MapFile:
    data = yaml.safe_load(path.read_text()) or {}
    root = Path(str(data.get("root") or ".")).expanduser()
    if not root.is_absolute():
        root = (path.parent / root).resolve()
    entries = data.get("entries") or []
    for e in entries:
        for k in LIST_FIELDS:
            if isinstance(e.get(k), str):
                e[k] = [e[k]]
    return MapFile(path, root, entries)


def load_all(directory: Path) -> list[MapFile]:
    return [load_file(p) for p in sorted(directory.glob("*.yaml"))]


def iter_entries(maps: list[MapFile]):
    for m in maps:
        for e in m.entries:
            yield m, e


def match_token(entry: dict) -> str | None:
    """String expected on a cited line: explicit `match`, else the first number in `value`."""
    if entry.get("match"):
        return str(entry["match"])
    val = entry.get("value")
    if val is None:
        return None
    m = NUMBER_RE.search(str(val))
    return m.group(0) if m else str(val)


def parse_ref(ref: str) -> tuple[str, int | None, str | None]:
    m = REF_RE.match(ref.strip())
    if not m:
        return ref, None, None
    line = int(m.group("line")) if m.group("line") else None
    return m.group("path").strip(), line, m.group("anchor")


# --- git ---------------------------------------------------------------------


def _git(root: Path, *args: str) -> tuple[int, str]:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return r.returncode, r.stdout.strip()


def head_commit(root: Path, script: str | None) -> tuple[str | None, bool]:
    """(HEAD sha, script has uncommitted changes)."""
    rc, sha = _git(root, "rev-parse", "HEAD")
    if rc != 0:
        return None, False
    dirty = False
    if script:
        _, out = _git(root, "status", "--porcelain", "--", script)
        dirty = bool(out)
    return sha, dirty


def commit_exists(root: Path, sha: str) -> bool | None:
    """True/False, or None when root isn't a git repo."""
    rc, _ = _git(root, "rev-parse", "--git-dir")
    if rc != 0:
        return None
    rc, _ = _git(root, "cat-file", "-e", f"{sha}^{{commit}}")
    return rc == 0


# --- validate ----------------------------------------------------------------


def validate(maps: list[MapFile], today: date | None = None, stale_after_days: int = 30, check_git: bool = True) -> Report:
    rep = Report()
    today = today or date.today()
    seen: dict[str, Path] = {}
    all_ids = {e.get("id") for _, e in iter_entries(maps)}
    for m, e in iter_entries(maps):
        eid = e.get("id")
        where = f"{m.path.name}:{eid}"
        if not eid:
            rep.errors.append(f"{m.path.name}: entry without id: {e}")
            continue
        if eid in seen:
            rep.errors.append(f"{where}: duplicate id (also in {seen[eid].name})")
        seen[eid] = m.path
        etype = e.get("type")
        if etype not in TYPES:
            rep.errors.append(f"{where}: type {etype!r} not in {sorted(TYPES)}")
            continue
        for k in REQUIRED[etype]:
            if not e.get(k):
                rep.errors.append(f"{where}: missing {k}")
        for dep in e.get("evidence") or []:
            if dep not in all_ids:
                rep.errors.append(f"{where}: evidence {dep!r} is not an entry id")

        for k in ["source_script", "source_data", "output_artifacts"]:
            vals = e.get(k) or []
            for rel in [vals] if isinstance(vals, str) else vals:
                if not (m.root / Path(rel).expanduser()).exists():
                    rep.errors.append(f"{where}: {k} {rel} does not exist")

        tok = match_token(e)
        for ref in e.get("referenced_in") or []:
            rel, line, _ = parse_ref(ref)
            p = m.root / rel
            if not p.exists():
                rep.errors.append(f"{where}: referenced_in {rel} does not exist")
                continue
            if line and tok:
                lines = p.read_text(errors="replace").splitlines()
                if line > len(lines) or tok not in lines[line - 1]:
                    rep.errors.append(f"{where}: {tok!r} not found on {rel}:L{line} (value changed or line moved)")

        if e.get("source_script") and etype in {"metric", "figure", "table"}:
            sha = e.get("commit")
            if not sha:
                rep.warnings.append(f"{where}: no commit recorded")
            elif check_git:
                ok = commit_exists(m.root, str(sha))
                if ok is False:
                    rep.errors.append(f"{where}: commit {sha} not in {m.root}")
            if e.get("dirty"):
                rep.warnings.append(f"{where}: produced from uncommitted code at {sha}")
        if not e.get("verified"):
            rep.warnings.append(f"{where}: not verified" + (f" ({e['resolution_needed']})" if e.get("resolution_needed") else ""))
        elif lv := e.get("last_verified"):
            try:
                age = (today - date.fromisoformat(str(lv))).days
                if stale_after_days and age > stale_after_days:
                    rep.warnings.append(f"{where}: last verified {age} days ago")
            except ValueError:
                rep.errors.append(f"{where}: last_verified {lv!r} is not YYYY-MM-DD")
    return rep


# --- query -------------------------------------------------------------------


def query(maps: list[MapFile], term: str | None = None, script: str | None = None,
          data: str | None = None, ref: str | None = None) -> list[dict]:
    out = []
    for m, e in iter_entries(maps):
        hit = True
        if term is not None:
            t = term.lower()
            hay = " ".join(str(e.get(k, "")) for k in ("id", "value", "description", "match")).lower()
            hit = t in hay
        if hit and script is not None:
            hit = fnmatch.fnmatch(str(e.get("source_script") or ""), script) or str(e.get("source_script") or "").endswith(script)
        if hit and data is not None:
            hit = any(d == data or d.endswith(data) or fnmatch.fnmatch(d, data) for d in e.get("source_data") or [])
        if hit and ref is not None:
            hit = any(parse_ref(r)[0] == ref or parse_ref(r)[0].endswith(ref) for r in e.get("referenced_in") or [])
        if hit:
            out.append({"map": m.path.name, **e})
    return out


# --- orphans -----------------------------------------------------------------


def orphan_numbers(doc: Path, maps: list[MapFile], min_len: int = 2) -> list[tuple[int, str]]:
    """Numbers in `doc` that no entry claims. Lines containing 'nosource' are skipped.

    Only decimals, percents and comma-grouped numbers are checked (plain integers like
    section numbers and years would drown the signal).
    """
    known: set[str] = set()
    for _, e in iter_entries(maps):
        for k in ("value", "match"):
            if e.get(k) is not None:
                known |= {t.rstrip("%") for t in NUMBER_RE.findall(str(e[k]))}
    hits = []
    in_code = False
    for i, line in enumerate(doc.read_text(errors="replace").splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if in_code or SKIP_MARK in line:
            continue
        for mt in NUMBER_RE.finditer(line):
            tok = mt.group(0)
            if not any(c in tok for c in ".,%") or len(tok) < min_len:
                continue
            if tok.rstrip("%") not in known:
                hits.append((i, tok))
    return hits


def orphan_files(maps: list[MapFile], root: Path, pattern: str, field_name: str) -> list[str]:
    """Files under root matching pattern that no entry lists in field_name."""
    used = set()
    for _, e in iter_entries(maps):
        v = e.get(field_name) or []
        used |= {v} if isinstance(v, str) else set(v)
    return sorted(str(p.relative_to(root)) for p in root.glob(pattern) if p.is_file() and str(p.relative_to(root)) not in used)


def unreferenced(maps: list[MapFile]) -> list[str]:
    return [f"{m.path.name}:{e.get('id')}" for m, e in iter_entries(maps)
            if e.get("type") != "citation" and not e.get("referenced_in")]


# --- add ---------------------------------------------------------------------


def add_entry(path: Path, entry: dict, root: str | None = None) -> None:
    """Append one entry to a map file, creating it if needed. Rolls back if the result won't parse."""
    if path.exists():
        existing = load_file(path)
        if any(e.get("id") == entry["id"] for e in existing.entries):
            raise ValueError(f"id {entry['id']!r} already in {path.name}")
        text = path.read_text()
        if not re.search(r"^entries:", text, re.M):
            raise ValueError(f"{path.name} has no top-level 'entries:' key")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = f"# Source map. Schema: harnesses/source_mapping/README.md\nroot: {root or '.'}\nentries:\n"
    if not text.endswith("\n"):
        text += "\n"
    new = text + yaml.safe_dump([entry], sort_keys=False, allow_unicode=True, width=120)
    try:
        data = yaml.safe_load(new)
        assert data["entries"][-1]["id"] == entry["id"]
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"append would corrupt {path.name} (is 'entries:' the last key?): {e}") from e
    path.write_text(new)


# --- graph -------------------------------------------------------------------


def to_dot(maps: list[MapFile]) -> str:
    lines = ["digraph source_map {", "  rankdir=LR; node [fontsize=10];"]
    q = json.dumps
    for _, e in iter_entries(maps):
        eid = e["id"]
        label = f"{eid}\n{e['value']}" if e.get("value") is not None else eid
        lines.append(f"  {q(eid)} [shape=box, label={q(label)}];")
        if s := e.get("source_script"):
            lines.append(f"  {q(s)} [shape=ellipse]; {q(s)} -> {q(eid)};")
        for d in e.get("source_data") or []:
            lines.append(f"  {q(d)} [shape=cylinder]; {q(d)} -> {q(eid)} [style=dashed];")
        for dep in e.get("evidence") or []:
            lines.append(f"  {q(dep)} -> {q(eid)} [style=dotted];")
        for r in e.get("referenced_in") or []:
            doc = parse_ref(r)[0]
            lines.append(f"  {q(doc)} [shape=note]; {q(eid)} -> {q(doc)};")
    lines.append("}")
    return "\n".join(dict.fromkeys(lines))  # dedupe repeated node lines, keep order


# --- CLI ---------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", help="source map directory (default: source_mapping.dir)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="append an entry (records HEAD commit of the project root)")
    a.add_argument("--map", required=True, help="map name (file <dir>/<map>.yaml)")
    a.add_argument("--root", help="project root, only used when creating a new map file")
    a.add_argument("--id", required=True)
    a.add_argument("--type", required=True, choices=sorted(TYPES))
    a.add_argument("--value")
    a.add_argument("--match", help="string to look for on cited lines, if not the value's first number")
    a.add_argument("--description", default="")
    a.add_argument("--script")
    a.add_argument("--command", help="exact command that produced it")
    a.add_argument("--data", action="append", default=[])
    a.add_argument("--out", action="append", default=[], help="output artifact (repeatable)")
    a.add_argument("--ref", action="append", default=[], help="path[:L<n>|#anchor] where it is cited (repeatable)")
    a.add_argument("--evidence", action="append", default=[], help="entry id backing a claim (repeatable)")
    a.add_argument("--commit", help="override; default is HEAD of the project root")
    a.add_argument("--verified", action="store_true")

    qp = sub.add_parser("query", help="look up entries (backward by term, forward by --script/--data)")
    qp.add_argument("term", nargs="?")
    qp.add_argument("--script")
    qp.add_argument("--data")
    qp.add_argument("--ref")

    v = sub.add_parser("validate", help="check schema, files, cited lines, commits, staleness")
    v.add_argument("--strict", action="store_true", help="warnings also fail")
    v.add_argument("--no-git", action="store_true")

    o = sub.add_parser("orphans", help="numbers/files with no entry, entries cited nowhere")
    o.add_argument("--map", help="restrict file globs to this map's root (default: first map)")
    o.add_argument("--doc", action="append", default=[], help="document to scan for unmapped numbers (relative to root)")
    o.add_argument("--scripts", help="glob of scripts that should each produce something, e.g. 'scripts/*.py'")
    o.add_argument("--artifacts", help="glob of output files that should each be mapped, e.g. 'figures/*'")

    sub.add_parser("graph", help="Graphviz DOT on stdout")

    args = ap.parse_args(argv)
    log = setup("source_mapping")
    d = Path(args.dir).expanduser() if args.dir else map_dir()
    maps = load_all(d) if d.exists() else []

    if args.cmd == "add":
        path = d / f"{args.map}.yaml"
        root = load_file(path).root if path.exists() else Path(args.root or ".").expanduser().resolve()
        entry: dict[str, Any] = {"id": args.id, "type": args.type}
        for k, val in [("value", args.value), ("match", args.match), ("description", args.description),
                       ("source_script", args.script), ("command", args.command)]:
            if val:
                entry[k] = val
        for k, val in [("source_data", args.data), ("output_artifacts", args.out),
                       ("referenced_in", args.ref), ("evidence", args.evidence)]:
            if val:
                entry[k] = val
        sha, dirty = (args.commit, False) if args.commit else head_commit(root, args.script)
        if sha:
            entry["commit"] = sha
        if dirty:
            entry["dirty"] = True
            log.warning("{} has uncommitted changes; commit {} does not reproduce this value", args.script, sha[:10])
        entry["verified"] = bool(args.verified)
        if args.verified:
            entry["last_verified"] = date.today().isoformat()
        try:
            add_entry(path, entry, root=args.root)
        except ValueError as e:
            log.error("{}", e)
            return 1
        log.info("added {} to {}", args.id, path)
        return 0

    if args.cmd == "query":
        hits = query(maps, args.term, args.script, args.data, args.ref)
        print(yaml.safe_dump(hits, sort_keys=False, allow_unicode=True) if hits else "no match", end="")
        return 0 if hits else 1

    if args.cmd == "validate":
        stale = int(config.get("source_mapping.stale_after_days", 30) or 0)
        rep = validate(maps, stale_after_days=stale, check_git=not args.no_git)
        for w in rep.warnings:
            print(f"WARN  {w}")
        for e in rep.errors:
            print(f"ERROR {e}")
        print(f"{sum(len(m.entries) for m in maps)} entries, {len(rep.errors)} errors, {len(rep.warnings)} warnings")
        return 1 if rep.errors or (args.strict and rep.warnings) else 0

    if args.cmd == "orphans":
        if not maps:
            log.error("no map files in {}", d)
            return 2
        m = next((x for x in maps if x.path.stem == args.map), maps[0]) if args.map else maps[0]
        found = 0
        for doc in args.doc:
            for line, tok in orphan_numbers(m.root / doc, maps):
                print(f"number   {doc}:L{line}  {tok}")
                found += 1
        if args.scripts:
            for s in orphan_files(maps, m.root, args.scripts, "source_script"):
                print(f"script   {s}  (produces nothing mapped)")
                found += 1
        if args.artifacts:
            for s in orphan_files(maps, m.root, args.artifacts, "output_artifacts"):
                print(f"artifact {s}  (no entry)")
                found += 1
        for s in unreferenced(maps):
            print(f"entry    {s}  (cited nowhere)")
            found += 1
        return 1 if found else 0

    if args.cmd == "graph":
        print(to_dot(maps))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
