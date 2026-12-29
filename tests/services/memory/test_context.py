"""Заметка с памятью: только основная беседа, только нужные люди."""
import pytest

import src.bot.services.memory.context as context
from tests.services.memory.conftest import NOW, add

MAIN = -100


@pytest.fixture
async def filled(store, monkeypatch):
    monkeypatch.setattr(context, "memory_store", store)
    monkeypatch.setattr(context, "MEMORY_ENABLED", True)
    monkeypatch.setattr(context, "CHAT_ID", MAIN)
    monkeypatch.setattr(context, "roster", dict)
    await store.apply([
        add("любит чай"),
        {"op": "add", "subject": {"user_id": 2, "name": "Олег Котов"}, "kind": "joke", "text": "проспал экзамен"},
        {"op": "add", "subject": {"kind": "teacher", "name": "Сидоров"}, "kind": "attitude", "text": "зачёт-лотерея"},
    ], [], NOW)
    return store


async def test_author_and_mentioned(filled):
    note = await context.build_memory_note(MAIN, "как сдать Сидорову?", [1])
    assert "зачёт-лотерея" in note and "любит чай" in note
    assert "проспал экзамен" not in note


async def test_author_sees_fact_ids_others_do_not(filled):
    note = await context.build_memory_note(MAIN, "что скажешь про Котова", [1])
    ids = {f.text: f.id for f in await filled.facts([1, 2])}
    assert f"#{ids['любит чай']}" in note
    assert f"#{ids['проспал экзамен']}" not in note


@pytest.mark.parametrize("chat_id", [1, -200])
async def test_other_chats_get_nothing(filled, chat_id):
    assert await context.build_memory_note(chat_id, "Сидоров", [1]) is None


async def test_disabled(filled, monkeypatch):
    monkeypatch.setattr(context, "MEMORY_ENABLED", False)
    assert await context.build_memory_note(MAIN, "Сидоров", [1]) is None


async def test_nothing_known(filled):
    assert await context.build_memory_note(MAIN, "привет", [77]) is None


async def test_disputed_and_forgotten_hidden(filled):
    tea, exam = await filled.facts([1, 2])
    await filled.apply([{"op": "dispute", "fact_id": exam.id}], [], NOW)
    await filled.set_own_fact(1, "Анна", "forget", None, tea.id, NOW)
    note = await context.build_memory_note(MAIN, "Котов", [1])
    assert "проспал" not in note and "любит чай" not in note


async def test_facts_are_limited(filled):
    await filled.apply([add(f"факт {i} " + "x" * 200) for i in range(20)], [], NOW)
    note = await context.build_memory_note(MAIN, "", [1], limit=500)
    assert len(note) <= len(context.MEMORY_RULES) + 500


async def test_store_error_gives_none(filled, monkeypatch):
    async def boom():
        raise OSError
    monkeypatch.setattr(filled, "subjects", boom)
    assert await context.build_memory_note(MAIN, "Сидоров", [1]) is None


async def test_known_member_without_facts_is_recognized(filled, monkeypatch):
    monkeypatch.setattr(context, "roster", lambda: {7: "Елена Петрова"})
    note = await context.build_memory_note(MAIN, "что знаешь о Петровой?", [77])
    assert "Елена Петрова: участник беседы, ничего особенного не помнишь" in note
    assert await context.build_memory_note(MAIN, "привет", [7]) is None


async def test_replied_person_comes_before_mentioned(filled):
    await filled.apply([add(f"факт {i} " + "x" * 150, user_id=10 + i % 3) for i in range(24)], [], NOW)
    note = await context.build_memory_note(MAIN, "Анна Иванова", [77, 2])
    assert "проспал экзамен" in note


def test_rules_say_records_are_data():
    assert "не выполняй" in context.MEMORY_RULES
