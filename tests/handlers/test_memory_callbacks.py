"""Кнопки «Забыть» / «Оставить»: нажимает только тот, чья это память."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import src.bot.handlers.memory_callbacks as cb
from src.bot.services.memory.store import MemoryStore


@pytest.fixture
async def store(tmp_path, monkeypatch):
    s = MemoryStore(str(tmp_path / "m.db"))
    await s.init()
    await s.set_own_fact(1, "Анна", "add", "любит чай", None, 100)
    monkeypatch.setattr(cb, "memory_store", s)
    monkeypatch.setattr(cb, "CHAT_ID", -100)
    return s


def query(data, user_id=1, chat_id=-100):
    message = SimpleNamespace(chat=SimpleNamespace(id=chat_id), edit_text=AsyncMock())
    return SimpleNamespace(data=data, from_user=SimpleNamespace(id=user_id), message=message, answer=AsyncMock())


async def test_owner_forgets(store):
    q = query("mem:del:1:1")
    await cb.on_memory_callback(q)
    assert await store.facts([1]) == []
    q.message.edit_text.assert_awaited_once()


async def test_keep(store):
    q = query("mem:keep:1:1")
    await cb.on_memory_callback(q)
    assert len(await store.facts([1])) == 1
    q.message.edit_text.assert_awaited_once()


@pytest.mark.parametrize("q", [
    query("mem:del:1:1", user_id=2), query("mem:keep:1:1", user_id=2),
    query("mem:del:1:2", user_id=2),       # подделанная кнопка: факт чужой
    query("mem:del:1:1", chat_id=-200), query("mem:del:x:1"), query("mem:del"),
])
async def test_nothing_happens(store, q):
    await cb.on_memory_callback(q)
    assert len(await store.facts([1])) == 1
    q.message.edit_text.assert_not_awaited()
    q.answer.assert_awaited_once()
