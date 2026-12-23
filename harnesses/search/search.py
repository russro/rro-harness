#!/usr/bin/env python3
"""Look something up in the agent's own notes and in everything written in the chat.

  search.py "backup disk full" "restic out of space" "bucket quota"     each quoted part is another way to say it
  search.py messages.db#1234                                            what was written from that message on

It finds words, not meanings: "car" does not find "vehicle". So give the words the person used and 3 to 5 other wordings at once, the way the note or
the message may have put it: names of things and people, the technical term and the everyday one.

Searched: the .md files in the workspace and the message database. There is no index to keep: it reads them each time, which takes a second or two for
some ten thousand messages. RROH_WORKSPACE and RROH_MESSAGES (databases, separated by ":") say where they are; without them config.yaml does.
"""
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

SKIP = {"node_modules", "venv", "__pycache__", "logs", "prompts"}  # made by programs; so are hidden folders
BIGGEST = 300_000  # bytes; longer files are whole books: grep those
SECTION, SMALL, TALK = 1200, 300, 2000  # characters: a longer section is cut between its paragraphs, into pieces of at least SMALL; a longer talk between messages
SHOWN, EXCERPT = 8, 500  # results, and characters of each

HEADER = re.compile(r"^\[[^\]|]*\|[^\]]*\]\s*")  # the bridge puts "[Manager | claude:opus]" in front, which says nothing about the subject
STATUS = ("🚀", "[System")  # not worth finding
NO_SPACES = re.compile(r"([\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af])")  # Japanese, Chinese, Korean: there each character counts as a word
COMMON = set(
    """a about after all also am an and any are as at be been before being but by can could did do does doing done for from get
    give go got had has have having he her here him his how i if in into is it its just know let like lmk make many me more much my no
    not now of off ok on once one or our out over please rn she should so some tell than that the their them then there these they
    this those to too u up us use using want was we were what whats when where which while who why will with would yeah yes you your""".split()
)


# --- what there is: pieces of text, each (where, title, text) ---

def split_notes(text: str) -> list[tuple[int, str, str]]:
    """(line, headings, text) per section. The headings above it stay with it, so a lone bullet still says what it is about."""
    found, path, block, fenced = [], [], [], False

    def flush():
        long, piece, size = sum(len(line) + 1 for _, line in block) > SECTION, [], 0
        for n, line in [*block, (0, None)]:
            if piece and (line is None or long and size >= SMALL and (not line.strip() or re.match(r"[-*] |\d+\. ", line))):
                body = "\n".join(x for _, x in piece).strip()
                if re.search(r"\w", body):
                    found.append((piece[0][0], " > ".join(h for _, h in path), body))
                piece, size = [], 0
            if line and (piece or line.strip()):
                piece.append((n, line))
                size += len(line)
        block.clear()

    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            fenced = not fenced
        heading = None if fenced else re.match(r"(#+) +(.*)", line)
        if heading:
            flush()
            path[:] = [p for p in path if p[0] < len(heading[1])] + [(len(heading[1]), heading[2].strip())]
        else:
            block.append((n, line))
    flush()
    return found


def notes(root: Path) -> tuple[list[tuple], int]:
    """The pieces of all notes, and how many files were too big. Links to folders count (big data may be on another drive), unless they
    lead to what lies next to this workspace: those may be other agents."""
    found, too_big, home, been = [], 0, root.resolve(), set()

    def ours(folder: Path) -> bool:
        real = folder.resolve()
        if folder.name in SKIP or folder.name.startswith(".") or real in been:
            return False
        been.add(real)
        return real.is_relative_to(home) or not (real.is_relative_to(home.parent) or home.is_relative_to(real))

    for folder, folders, files in os.walk(root, followlinks=True):
        folders[:] = sorted(f for f in folders if ours(Path(folder, f)))
        for file in (Path(folder, f) for f in sorted(files) if f.endswith(".md")):
            if file.is_symlink() or file.stat().st_size > BIGGEST:
                too_big += not file.is_symlink()
                continue
            name = file.relative_to(root)
            found += [(f"{name}:{n}", f"{file.stem} > {title}".removesuffix(" > "), body) for n, title, body in split_notes(file.read_text(errors="replace"))]
    return found, too_big


def rows(db: Path, more: str = "", *values) -> list[tuple]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=20)
    try:
        return con.execute(f"SELECT id, chat_id, sender_name, is_from_bot, timestamp, content FROM messages WHERE content != '' "
                           f"{more} ORDER BY chat_id, id", values).fetchall()
    finally:
        con.close()


def said(sender, from_bot, content) -> str:
    return f"{'Agent' if from_bot else sender or '?'}: {HEADER.sub('', content).strip()}"


def messages(db: Path, name: str) -> list[tuple]:
    """A message from the user with the agent's replies to it is one piece. What is being answered right now is left out: it would find itself."""
    found, piece, chat, size = [], [], None, 0
    for row, in_chat, sender, from_bot, ts, content in rows(db, "AND (is_from_bot = 1 OR addressed = 1)"):
        if from_bot and HEADER.sub("", content).startswith(STATUS):
            continue
        text = said(sender, from_bot, content)
        if in_chat != chat or not from_bot or size + len(text) > TALK:
            piece, chat, size = [], in_chat, 0
            found.append((f"{name}#{row}", f"{ts[:16].replace('T', ' ')} UTC", piece))
        piece.append(text)
        size += len(text)
    return [(where, title, "\n".join(piece)) for where, title, piece in found]


# --- the search ---

def words(text: str) -> list[str]:
    found = re.findall(r"[^\W_]+", text.lower())
    return list(dict.fromkeys(w for w in found if w not in COMMON and (len(w) > 1 or w.isdigit() or NO_SPACES.match(w))))


def spaced(text: str) -> str:
    return text if text.isascii() else NO_SPACES.sub(r" \1 ", text)


def index(pieces: list[tuple]) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.execute("CREATE VIRTUAL TABLE pieces USING fts5(title, text, content='', tokenize='porter unicode61')")
    con.executemany("INSERT INTO pieces (rowid, title, text) VALUES (?, ?, ?)", ((n, spaced(p[1]), spaced(p[2])) for n, p in enumerate(pieces)))
    return con


def ranked(con: sqlite3.Connection, wording: str, limit: int = 200) -> list[tuple[int, float]]:
    """(piece, score), best first: pieces with many of the words, and with the rare ones."""
    asked = " OR ".join(f'"{spaced(w).strip()}"' for w in words(wording))
    return con.execute("SELECT rowid, -bm25(pieces) AS score FROM pieces WHERE pieces MATCH ? ORDER BY score DESC, rowid LIMIT ?", (asked, limit)).fetchall() if asked else []


def search(con: sqlite3.Connection, wordings: list[str]) -> list[int]:
    """The pieces, best first. The scores of all wordings are added up."""
    scores = {}
    for wording in wordings:
        for piece, score in ranked(con, wording):
            scores[piece] = scores.get(piece, 0) + score
    return sorted(scores, key=lambda p: (-scores[p], p))


def excerpt(text: str, asked: list[str], size: int = EXCERPT) -> str:
    """The stretch of the text that holds most of the words asked for."""
    if len(text) <= size:
        return text
    stem = lambda w: re.escape(w[: max(4, len(w) - 2)] if w.isalpha() else w)  # noqa: E731  "trades" also finds "trading"; numbers as they are
    hits = sorted({(m.start(), w) for w in asked for m in re.finditer(r"\b" * w.isascii() + stem(w), text.lower())})
    best = max(hits, key=lambda h: (len({w for at, w in hits if h[0] <= at < h[0] + size * 0.8}), -h[0]), default=(0,))[0]
    start = max(0, best - size // 6)
    start = 0 if start < 40 else text.rfind(" ", 0, start) + 1
    return ("… " if start else "") + text[start : start + size].strip() + (" …" if start + size < len(text) else "")


# --- the command ---

def show(db: Path, row: str) -> str:
    """The talk from one message on."""
    chat = [r[1] for r in rows(db, "AND id = ?", int(row))]
    after = rows(db, "AND chat_id = ? AND id >= ? AND id < ?", chat[0], int(row), int(row) + 500) if chat else []
    out, size = [], 0
    for _, _, sender, from_bot, ts, content in after:
        out.append(f"[{ts[:16].replace('T', ' ')} UTC] {said(sender, from_bot, content)}")
        size += len(out[-1])
        if size > 6000:
            break
    return "\n".join(out) or "There is no such message."


def places() -> tuple[Path, list[Path]]:
    """The workspace and the message databases."""
    workspace, dbs = os.environ.get("RROH_WORKSPACE"), os.environ.get("RROH_MESSAGES")
    if not (workspace and dbs):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from core import config
        workspace, dbs = workspace or config.path("workspace"), dbs or str(config.path("bridge.db"))
    return Path(workspace), [Path(p) for p in dbs.split(":") if Path(p).is_file()]


def main(args: list[str]) -> int:
    if not args or any(re.match(r"--?\w+$", a) for a in args):  # there are no options
        print(__doc__.strip())
        return 0
    root, dbs = places()
    if one := re.fullmatch(r"(.+\.db)#(\d+)", args[0]):
        db = next((d for d in dbs if d.name == one[1]), None)  # only the databases named above, not any file
        print(show(db, one[2]) if db else "There is no such database.")
        return 0
    began = time.time()
    pieces, too_big = notes(root)
    count = len(pieces)
    for db in dbs:
        pieces += messages(db, db.name)
    con, seen, shown, talk = index(pieces), set(), 0, ""
    asked = words(" ".join(args))
    for n in search(con, args):
        where, title, text = pieces[n]
        if text in seen:  # copies of one text
            continue
        seen.add(text)
        shown += 1
        talk = talk or (where if n >= count else "")
        print(f"{shown}. {where}  ({title})\n{excerpt(text, asked)}\n")
        if shown == SHOWN:
            break
    if not shown:
        print("Nothing has these words. Try others: names, the technical term, how the other person would put it.\n")
    print(f"Searched {count} pieces of notes and {len(pieces) - count} of messages in {time.time() - began:.1f} s."
          + (f" Not searched: files over 300 KB ({too_big}; grep them)." if too_big else "")
          + (f" To read on: search.py {talk}" if talk else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
