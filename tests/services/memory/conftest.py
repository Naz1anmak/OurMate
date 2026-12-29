import pytest

from src.bot.services.memory.store import MemoryStore, RawMessage

DAY = 86400
NOW = 1_800_000_000


@pytest.fixture
async def store(tmp_path):
    s = MemoryStore(str(tmp_path / "memory.db"))
    await s.init()
    return s


def msg(message_id, text="привет", user_id=1, name="Анна Иванова", ts=NOW, reply_to_id=None):
    return RawMessage(message_id, ts, user_id, name, text, reply_to_id)


def add(text, user_id=1, kind="fact"):
    return {"op": "add", "subject": {"user_id": user_id, "name": "Анна Иванова"}, "kind": kind, "text": text}
