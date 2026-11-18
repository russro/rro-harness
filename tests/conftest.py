import pytest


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
