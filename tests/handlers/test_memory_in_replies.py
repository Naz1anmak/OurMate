"""Память участвует в ответах беседы и никогда — в ЛС."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import src.bot.handlers.chat_group as chat_group
import src.bot.handlers.chat_pm as chat_pm


def _message(chat_id, reply=None):
    user = SimpleNamespace(id=1, username="anna", full_name="Анна")
    return SimpleNamespace(message_id=chat_id, chat=SimpleNamespace(id=chat_id, type="supergroup"), from_user=user,
                           text="что скажешь про Котова", caption=None, reply_to_message=reply, entities=None,
                           bot=None, quote=None, external_reply=None)


async def test_group_reply_gets_note(monkeypatch):
    note, flow = AsyncMock(return_value="ПАМЯТЬ"), AsyncMock()
    monkeypatch.setattr(chat_group, "build_memory_note", note)
    monkeypatch.setattr(chat_group, "run_schedule_aware_response", flow)
    other = SimpleNamespace(id=2, username="oleg", full_name="Олег", is_bot=False)
    reply = SimpleNamespace(from_user=other, text="я проспал", caption=None, message_id=5)
    await chat_group.handle_group_chat(_message(-100, reply), "@bot", 42, None, None)
    chat_id, text, people = note.await_args.args
    assert chat_id == -100 and "Котова" in text and "проспал" in text and people == [1, 2]
    assert "Анна" not in text   # подпись автора не считается упоминанием
    assert {"role": "system", "content": "ПАМЯТЬ"} in flow.await_args.args[1]


async def test_private_chat_never_touches_memory(monkeypatch):
    flow = AsyncMock()
    monkeypatch.setattr(chat_pm, "run_schedule_aware_response", flow)
    assert not hasattr(chat_pm, "build_memory_note")
    await chat_pm.handle_private_chat(_message(1), "@bot", 42, None, None)
    assert "Котова" in str(flow.await_args.args[1])
    assert "Ниже — что ты помнишь" not in str(flow.await_args.args[1])
