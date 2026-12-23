"""Voice messages as text. Made on this machine: the audio never leaves it.

One worker with a queue on disk and a speech model (Whisper) that stays loaded, about 1.5 GB of memory.

    uv run --extra voice python -m harnesses.transcriber.transcriber       # the worker; keep it running (tmux, systemd)

Whoever has a recording asks for its text and waits, but not for ever:

    from harnesses.transcriber.transcriber import text_of
    text = await text_of(Path("voice.ogg"))     # None: no text, go on without

Nothing is lost if the worker is away: the job waits on disk, and one that was cut off is done again.
"""
from __future__ import annotations

import asyncio
import io
import os
import sqlite3
import time
from pathlib import Path

MODEL = os.environ.get("TRANSCRIBER_MODEL", "large-v3-turbo")
LONGEST = 30 * 60  # seconds of audio; more is a job, not a message, and its text would fill the prompt
TRIES = 3          # a recording during which the worker ended this often is given up: it may be the reason
PATIENCE = 300     # seconds that text_of waits
KEEP = 86400       # seconds that a text nobody fetched stays


def queue_path() -> Path:
    if path := os.environ.get("TRANSCRIBER_QUEUE"):
        return Path(path)
    from core import config
    return config.path("state_dir") / "transcriber" / "jobs.db"


class Jobs:
    """The queue. state: queued, working, done or failed. Sound and text are in it only as long as they are needed."""

    def __init__(self, path: Path | None = None):
        path = Path(path or queue_path())
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(path, timeout=30)
        path.chmod(0o600)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT DEFAULT 'queued', "
                        "tries INTEGER DEFAULT 0, sound BLOB, text TEXT, ended REAL)")
        self.db.commit()

    def add(self, sound: bytes) -> int:
        with self.db:
            return self.db.execute("INSERT INTO jobs (sound) VALUES (?)", (sound,)).lastrowid

    def recover(self) -> None:
        """At the start of the worker: what it was doing when it ended is done again, up to TRIES times."""
        with self.db:
            self.db.execute("UPDATE jobs SET state = 'queued' WHERE state = 'working'")
            self.db.execute("UPDATE jobs SET state = 'failed', sound = NULL, ended = ? WHERE state = 'queued' AND tries >= ?", (time.time(), TRIES))

    def take(self) -> tuple[int, bytes] | None:
        """The oldest job."""
        with self.db:
            self.db.execute("DELETE FROM jobs WHERE ended < ?", (time.time() - KEEP,))
            row = self.db.execute("SELECT id, sound FROM jobs WHERE state = 'queued' ORDER BY id LIMIT 1").fetchone()
            if row:
                self.db.execute("UPDATE jobs SET state = 'working', tries = tries + 1 WHERE id = ?", row[:1])
        return row

    def finish(self, job: int, text: str | None) -> None:
        with self.db:
            self.db.execute("UPDATE jobs SET state = ?, text = ?, sound = NULL, ended = ? WHERE id = ?",
                            ("failed" if text is None else "done", text, time.time(), job))

    def fetch(self, job: int) -> tuple[bool, str | None]:
        """(finished, text). A finished job is forgotten once it was fetched."""
        state, text = self.db.execute("SELECT state, text FROM jobs WHERE id = ?", (job,)).fetchone() or ("failed", None)
        if state not in ("done", "failed"):
            return False, None
        self.forget(job)
        return True, text

    def forget(self, job: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM jobs WHERE id = ?", (job,))


async def text_of(sound: Path, patience: float = PATIENCE, path: Path | None = None) -> str | None:
    """What is said in a recording; None if there is no text in time."""
    jobs = Jobs(path)
    try:
        job, until = jobs.add(Path(sound).read_bytes()), time.time() + patience
        while time.time() < until:
            finished, text = jobs.fetch(job)
            if finished:
                return text
            await asyncio.sleep(0.3)
        jobs.forget(job)
        return None
    finally:
        jobs.db.close()


# --- the worker ---

def whisper():
    """A function from sound to text. Runs on the processor; with a graphics card use device="cuda"."""
    import av
    from faster_whisper import BatchedInferencePipeline, WhisperModel, decode_audio
    model = BatchedInferencePipeline(WhisperModel(MODEL, device="cpu", compute_type="int8"))  # downloaded the first time

    def hear(sound: bytes) -> str:
        with av.open(io.BytesIO(sound)) as f:
            if (f.duration or 0) / av.time_base > LONGEST:
                raise ValueError(f"longer than {LONGEST // 60} minutes")
        segments, _ = model.transcribe(decode_audio(io.BytesIO(sound)), batch_size=8)  # recognizes the language, leaves out silence
        return "\n".join(s.text.strip() for s in segments) or "(no speech in it)"
    return hear


def turn(jobs: Jobs, hear) -> bool:
    """Do the oldest job, if there is one."""
    job = jobs.take()
    if not job:
        return False
    began = time.time()
    try:
        text = hear(job[1])
    except Exception as e:  # noqa: BLE001 - not audio, too long, out of memory
        print(f"[transcriber] job {job[0]} failed: {e!r}", flush=True)
        text = None
    jobs.finish(job[0], text)
    print(f"[transcriber] job {job[0]} took {time.time() - began:.1f} s", flush=True)  # never what was said
    return True


def main() -> None:
    jobs, hear = Jobs(), whisper()
    jobs.recover()
    print(f"[transcriber] {MODEL} is ready", flush=True)
    while True:
        if not turn(jobs, hear):
            time.sleep(0.3)


if __name__ == "__main__":
    main()
