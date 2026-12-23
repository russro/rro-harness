import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest
import yaml

# Hermetic config for the whole run, set before any core module is imported (core.log
# reads log_dir at import time): logs/state go to a throwaway dir instead of the repo,
# and a developer's real .env is never read.
_RUN_DIR = Path(tempfile.mkdtemp(prefix="rroh-tests-"))
atexit.register(shutil.rmtree, _RUN_DIR, ignore_errors=True)
_ROOT = Path(__file__).resolve().parent.parent
_cfg = yaml.safe_load((_ROOT / "config.example.yaml").read_text())
_cfg.update(log_dir=str(_RUN_DIR / "logs"), state_dir=str(_RUN_DIR / "state"))
(_RUN_DIR / "config.yaml").write_text(yaml.safe_dump(_cfg, allow_unicode=True))
os.environ["RROH_CONFIG"] = str(_RUN_DIR / "config.yaml")
os.environ["RROH_ENV_FILE"] = str(_RUN_DIR / "no.env")
# Agents run these tests too, and the settings of their own bot would change what is tested
for _var in [v for v in os.environ if v.startswith(("TELEGRAM_", "DISCORD_", "SLACK_", "BRIDGE_"))]:
    del os.environ[_var]


class FakeTelegram:
    """Stands in for core.bridge.TelegramAPI. Records sends, returns Telegram-shaped dicts."""

    def __init__(self, chat_id: int = 111):
        self.chat_id = chat_id
        self.sent: list[tuple] = []
        self.next_id = 1000

    def _msg(self, chat_id, text):
        self.next_id += 1
        return {"message_id": self.next_id, "chat": {"id": int(chat_id)}, "date": 1_700_000_000 + self.next_id,
                "from": {"id": 42, "first_name": "Bot", "is_bot": True}, "text": text}

    async def get_me(self):
        return {"id": 42, "username": "your_bot"}

    async def get_updates(self, offset):
        return []

    async def send_message(self, chat_id, text, reply_to=None):
        self.sent.append(("message", chat_id, text))
        return self._msg(chat_id, text)

    async def send_file(self, chat_id, path, caption=None):
        self.sent.append(("file", chat_id, str(path)))
        return self._msg(chat_id, caption or "")

    async def edit_message(self, chat_id, message_id, text):
        return {"message_id": message_id}

    async def delete_message(self, chat_id, message_id):
        return True

    async def download(self, file_id, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")
        return True


@pytest.fixture
def fake_tg():
    return FakeTelegram()


def tg_update(update_id, message_id, chat_id=111, text="hi", reply_to=None, sender_id=7, is_bot=False, **extra):
    msg = {"message_id": message_id, "chat": {"id": chat_id}, "date": 1_700_000_000 + message_id,
           "from": {"id": sender_id, "first_name": "User", "is_bot": is_bot}, "text": text, **extra}
    if reply_to:
        msg["reply_to_message"] = {"message_id": reply_to}
    return {"update_id": update_id, "message": msg}
