"""harnesses/transcriber, with a stand-in for the speech model."""
import asyncio

import pytest

from chat.memory import MemoryChat
from examples.minimal_bot import MinimalBot
from harnesses.transcriber import transcriber as tr


@pytest.fixture
def world(tmp_path):
    memo = tmp_path / "memo.ogg"
    memo.write_bytes(b"sound")
    return memo, tmp_path / "q" / "jobs.db"


def hear(sound):
    if sound != b"sound":
        raise ValueError("not audio")
    return "buy milk"


def heard(memo, path, hear=hear, patience=5):
    async def go():
        asking = asyncio.create_task(tr.text_of(memo, patience, path))
        await asyncio.sleep(0.05)
        jobs = tr.Jobs(path)
        assert hear is None or tr.turn(jobs, hear)
        return await asking
    return asyncio.run(go())


def test_the_text_comes_back_and_nothing_stays(world, capsys):
    assert heard(*world) == "buy milk"
    assert tr.Jobs(world[1]).db.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
    assert "milk" not in capsys.readouterr().out  # what people say is not in the log


def test_what_is_no_audio_gives_no_text(world):
    world[0].write_bytes(b"picture")
    assert heard(*world) is None


def test_it_never_waits_for_ever(world):
    assert heard(*world, hear=None, patience=0.5) is None


def test_a_job_that_was_cut_off_is_done_again_but_not_for_ever(world):
    jobs = tr.Jobs(world[1])
    job = jobs.add(b"sound")
    for _ in range(tr.TRIES):
        jobs.recover()
        assert jobs.take() == (job, b"sound")  # and then the power fails
    jobs.recover()
    assert jobs.take() is None and jobs.fetch(job) == (True, None)


def test_the_bot_puts_it_in_the_prompt(world):
    async def say(path):
        return "buy milk"
    bot = MinimalBot(MemoryChat({}), None, hear=say)
    assert asyncio.run(bot._file(world[0])).endswith("transcribed automatically]\nbuy milk")
    assert "transcribed" not in asyncio.run(bot._file(world[0].with_suffix(".png")))
