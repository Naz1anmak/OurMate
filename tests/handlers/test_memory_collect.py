"""Что из беседы попадает в память и что нет."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import src.bot.services.memory.collector as collector
from src.bot.services.memory.store import MemoryStore

MAIN = -100
TOPIC = 2


@pytest.fixture
async def store(tmp_path, monkeypatch):
    s = MemoryStore(str(tmp_path / "m.db"))
    await s.init()
    monkeypatch.setattr(collector, "memory_store", s)
    monkeypatch.setattr(collector, "MEMORY_ENABLED", True)
    monkeypatch.setattr(collector, "CHAT_ID", MAIN)
    monkeypatch.setattr(collector, "ANNOUNCEMENTS_TOPIC_ID", TOPIC)
    monkeypatch.setattr(collector, "MEMORY_EXCLUDE_IDS", frozenset({99}))
    monkeypatch.setattr(collector.birthday_service, "users",
                        [SimpleNamespace(user_id=1, name="Анна Петровна", last_name="Иванова",
                                         get_first_name=lambda: "Анна")])
    return s


def message(**kw):
    user = kw.pop("user", SimpleNamespace(id=1, is_bot=False, full_name="anya ✨"))
    base = dict(message_id=1, date=datetime(2026, 1, 1, tzinfo=timezone.utc), chat=SimpleNamespace(id=MAIN),
                from_user=user, sender_chat=None, text="привет", caption=None, is_topic_message=None,
                message_thread_id=None, reply_to_message=None, forward_origin=None)
    return SimpleNamespace(**{**base, **kw})


async def test_saves_main_chat_message_with_roster_name(store):
    await collector.collect(message(reply_to_message=SimpleNamespace(message_id=7)))
    saved = (await store.pending())[0]
    assert (saved.name, saved.text, saved.reply_to_id, saved.ts) == ("Анна Иванова", "привет", 7, 1767225600)


async def test_caption_and_unknown_name(store):
    user = SimpleNamespace(id=5, is_bot=False, full_name="Гость")
    await collector.collect(message(text=None, caption="фото с пары", user=user))
    saved = (await store.pending())[0]
    assert (saved.name, saved.text) == ("Гость", "фото с пары")


async def test_forward_is_marked(store):
    await collector.collect(message(forward_origin=object()))
    assert (await store.pending())[0].text == "[переслано] привет"


async def test_edit_updates_text(store):
    await collector.collect(message())
    await collector.collect_edit(message(text="пока"))
    assert [m.text for m in await store.pending()] == ["пока"]


@pytest.mark.parametrize("kw", [
    {"chat": SimpleNamespace(id=1)},
    {"chat": SimpleNamespace(id=-200)},
    {"user": SimpleNamespace(id=3, is_bot=True, full_name="Bot")},
    {"user": SimpleNamespace(id=99, is_bot=False, full_name="X")},
    {"is_topic_message": True, "message_thread_id": 50},
    {"text": None},
    {"user": None},
])
async def test_not_saved(store, kw):
    await collector.collect(message(**kw))
    assert await store.pending() == []


async def test_disabled(store, monkeypatch):
    monkeypatch.setattr(collector, "MEMORY_ENABLED", False)
    await collector.collect(message())
    assert await store.pending() == []


async def test_announcement_goes_to_own_table(store):
    await collector.collect(message(is_topic_message=True, message_thread_id=TOPIC, text="Оплата до 15"))
    assert await store.pending() == []
    assert len(await store.search_announcements(["оплата"])) == 1


async def test_edit_of_unknown_message_is_ignored(store):
    await collector.collect_edit(message(text="пока"))
    assert await store.pending() == []


async def test_store_error_is_swallowed(store, monkeypatch):
    async def boom(_):
        raise OSError("диск")
    monkeypatch.setattr(store, "save_message", boom)
    await collector.collect(message())


async def test_chat_handler_collects_before_trigger_gate(monkeypatch):
    import src.bot.handlers.chat as chat
    seen = []

    async def spy(m):
        seen.append(m)
    monkeypatch.setattr(chat, "collect", spy)
    monkeypatch.setattr(chat, "CHAT_ID", MAIN)
    monkeypatch.setattr(chat.birthday_service, "link_user_id", lambda *a: None)

    async def no_bot(_):
        raise RuntimeError
    monkeypatch.setattr(chat, "get_cached_bot_identity", no_bot)
    monkeypatch.setattr(chat, "get_cached_bot_info", lambda: None)
    m = SimpleNamespace(text="без упоминания бота", bot=None, chat=SimpleNamespace(type="supergroup", id=MAIN),
                        from_user=SimpleNamespace(id=1, username="a"))
    await chat.on_mention_or_reply(m, app=None)
    assert seen == [m]
