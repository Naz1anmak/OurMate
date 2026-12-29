"""Тулы памяти: только основная беседа и только о себе."""
from unittest.mock import AsyncMock

import pytest

import src.bot.tools.memory_tools as mt
from src.bot.services.memory.store import MemoryStore, RawMessage

MAIN = {"is_group_main": True, "bot": AsyncMock(), "chat_id": -100, "command_message_id": 5, "user_id": 1, "first_name": "Анна", "username": "anna"}


@pytest.fixture
async def store(tmp_path, monkeypatch):
    s = MemoryStore(str(tmp_path / "m.db"))
    await s.init()
    monkeypatch.setattr(mt, "memory_store", s)
    monkeypatch.setattr(mt, "MEMORY_EXCLUDE_IDS", frozenset({99}))
    return s


@pytest.mark.parametrize("call", [
    lambda ctx: mt.update_my_memory(action="add", text="а", tool_context=ctx),
    lambda ctx: mt.search_announcements(words=["оплата"], tool_context=ctx),
])
@pytest.mark.parametrize("ctx", [{"user_id": 1}, {"is_group_main": False, "user_id": 1}])
async def test_only_main_chat(store, call, ctx):
    assert await call(ctx) == {"error": "chat_only"}


async def test_user_id_comes_from_context(store):
    assert (await mt.update_my_memory(action="add", text="играю на гитаре", user_id=2, tool_context=MAIN))["ok"]
    subjects = await store.subjects()
    assert [s.user_id for s in subjects] == [1]


async def test_foreign_fact_not_found(store):
    await store.set_own_fact(2, "Олег", "add", "рыбак", None, 100)
    for action, text in (("forget", None), ("update", "враньё")):
        got = await mt.update_my_memory(action=action, text=text, fact_id=1, tool_context=MAIN)
        assert got == {"error": "not_found"}
    assert (await store.facts([1]))[0].text == "рыбак"


@pytest.mark.parametrize("kw", [
    {"action": "add"}, {"action": "add", "text": "x" * 301}, {"action": "forget"},
    {"action": "update", "fact_id": 1}, {"action": "drop", "text": "а"},
])
async def test_bad_arguments(store, kw):
    assert await mt.update_my_memory(**kw, tool_context=MAIN) == {"error": "bad_arguments"}


async def test_excluded_user(store):
    ctx = {**MAIN, "user_id": 99}
    assert await mt.update_my_memory(action="add", text="а", tool_context=ctx) == {"error": "excluded"}


async def test_own_edit_keeps_known_name(store):
    await store.set_own_fact(1, "Анна Иванова", "add", "а", None, 100)
    await mt.update_my_memory(action="add", text="б", tool_context=MAIN)
    assert (await store.subjects())[0].name == "Анна Иванова"


async def test_announcement_has_date(store):
    await store.save_announcement(RawMessage(1, 1736899200, 5, "Староста", "Оплата до 20 числа"))
    got = await mt.search_announcements(words=["оплат"], tool_context=MAIN)
    assert got["announcements"] == [{"date": "15.01.2025", "author": "Староста", "text": "Оплата до 20 числа"}]


async def test_registry_empty_when_disabled(monkeypatch):
    monkeypatch.setattr(mt, "MEMORY_ENABLED", False)
    assert mt.build_memory_registry().schemas() == []
    monkeypatch.setattr(mt, "MEMORY_ENABLED", True)
    monkeypatch.setattr(mt, "ANNOUNCEMENTS_TOPIC_ID", None)
    assert [n for n, _ in mt.build_memory_registry().items()] == ["update_my_memory"]
    monkeypatch.setattr(mt, "ANNOUNCEMENTS_TOPIC_ID", 2)
    assert len(mt.build_memory_registry().schemas()) == 2


async def test_list_shows_all_own_facts(store):
    for i in range(12):
        await store.set_own_fact(1, "Анна", "add", f"факт {i}", None, 100)
    await store.set_own_fact(2, "Олег", "add", "чужое", None, 100)
    got = await mt.update_my_memory(action="list", tool_context=MAIN)
    assert len(got["facts"]) == 12 and "чужое" not in str(got)


async def test_own_fact_cannot_be_about_another_member(store, monkeypatch):
    monkeypatch.setattr(mt, "roster", lambda: {1: "Анна Иванова", 2: "Олег Котов"})
    got = await mt.update_my_memory(action="add", text="Котов проспал экзамен", tool_context=MAIN)
    assert got == {"error": "about_others"}
    assert (await mt.update_my_memory(action="add", text="Анна любит чай", tool_context=MAIN))["ok"]


async def test_forget_only_asks(store):
    await store.set_own_fact(1, "Анна", "add", "любит <чай>", None, 100)
    bot = AsyncMock()
    got = await mt.update_my_memory(action="forget", fact_id=1, tool_context={**MAIN, "bot": bot})
    assert got["ok"] and got["_silent"]
    assert "&lt;чай&gt;" in bot.send_message.await_args.args[1]
    buttons = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0]
    assert [b.callback_data for b in buttons] == ["mem:del:1:1", "mem:keep:1:1"]
    assert len(await store.facts([1])) == 1
