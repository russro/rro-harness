"""harnesses/search, with made-up notes and the real message store."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.store import MessageStore

SEARCH = Path(__file__).resolve().parents[1] / "harnesses/search/search.py"


@pytest.fixture
def ann(tmp_path):
    ws = tmp_path / "ann"
    for name, text in {"notes/garden.md": "# Garden\n\n## Tomatoes\nThe seedlings go out after the last frost.\n\n## Compost\nTurn the heap monthly.\n",
                       "notes/porto.md": "The ferry leaves at nine from the old harbour.", ".hidden/x.md": "ferry", "node_modules/x.md": "ferry",
                       "book.md": "ferry " * 60_000, "../bob/secret.md": "ferry: a secret of Bob"}.items():
        (ws / name).parent.mkdir(parents=True, exist_ok=True)
        (ws / name).write_text(text)
    (ws / "bob").symlink_to(tmp_path / "bob")
    store = MessageStore(tmp_path / "messages.db")

    def say(text, bot=False, done=True):
        n = len(store.recent(1000)) + 1
        store.store({"message_id": n, "chat": {"id": 1}, "date": 1_700_000_000 + n, "from": {"id": 7, "first_name": "Ann"}, "text": text}, is_from_bot=bot)
        if done:
            store.mark_addressed([n])

    def search(*args):
        r = subprocess.run([sys.executable, SEARCH, *args], capture_output=True, text=True,
                           env={**os.environ, "RROH_WORKSPACE": str(ws), "RROH_MESSAGES": str(tmp_path / "messages.db")})
        assert r.returncode == 0 and not r.stderr, r.stderr
        return r.stdout
    return say, search


def test_a_note_with_its_place(ann):
    out = ann[1]("when do seedlings go out")
    assert out.startswith("1. notes/garden.md:4  (garden > Garden > Tomatoes)\nThe seedlings go out") and "Compost" not in out


def test_only_its_own_notes(ann):
    out = ann[1]("ferry")
    assert "notes/porto.md:1" in out and "2. " not in out and "files over 300 KB (1;" in out


def test_several_wordings_find_a_message_with_its_answer(ann):
    say, search = ann
    say("Which vehicle did we settle on?")
    say("[Manager | claude:opus] The blue estate.", bot=True)
    assert "estate" not in search("car we bought")
    out = search("car we bought", "vehicle")
    assert "Ann: Which vehicle did we settle on?\nAgent: The blue estate." in out
    assert "Agent: The blue estate." in search("messages.db#1") and "no such database" in search("other.db#1")


def test_the_question_does_not_find_itself(ann):
    say, search = ann
    say("the plumber is called Okafor")
    say("what was the plumber's name again?", done=False)
    out = search("plumber name")
    assert "Okafor" in out and "again" not in out
