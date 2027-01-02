"""Закреп без права закреплять: владелец узнаёт, а бот пробует снова при следующем обновлении."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest

import src.bot.scheduler.pinned_schedule_scheduler as ps

OWNER, CHAT = 1, -100
DENIED = TelegramBadRequest(method=None, message="not enough rights to manage pinned messages in the chat")


@pytest.fixture
def sched(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "PINNED_SCHEDULE_MESSAGE_FILE", tmp_path / "id.txt")
    monkeypatch.setattr(ps, "CHAT_ID", CHAT)
    monkeypatch.setattr(ps, "OWNER_CHAT_ID", OWNER)
    monkeypatch.setattr(ps, "_build_pinned_text", lambda: "пары")
    bot = AsyncMock()
    bot.send_message.return_value = SimpleNamespace(message_id=50)
    return ps.PinnedScheduleScheduler(bot)


def sent_to(sched, chat_id):
    return [c for c in sched.bot.send_message.await_args_list if c.args[0] == chat_id]


async def test_denied_pin_tells_owner_and_not_logged_as_pinned(sched, caplog):
    caplog.set_level("INFO")
    sched.bot.pin_chat_message.side_effect = DENIED
    await sched.update_now()
    assert len(sent_to(sched, OWNER)) == 1 and "прав" in sent_to(sched, OWNER)[0].args[1]
    assert "и закреплён" not in caplog.text


async def test_retries_until_pinned_then_stops(sched):
    sched.bot.pin_chat_message.side_effect = DENIED
    await sched.update_now()
    await sched.update_now()
    assert len(sent_to(sched, OWNER)) == 1      # об одном и том же пишем один раз
    assert len(sent_to(sched, CHAT)) == 1       # новое сообщение в беседу не шлём
    sched.bot.pin_chat_message.side_effect = None
    await sched.update_now()
    calls = sched.bot.pin_chat_message.await_count
    assert sched.bot.pin_chat_message.await_args.args == (CHAT, 50)
    assert sched.bot.pin_chat_message.await_args.kwargs["disable_notification"] is True
    await sched.update_now()
    assert sched.bot.pin_chat_message.await_count == calls


async def test_retry_survives_restart_and_old_file_format(sched):
    ps.PINNED_SCHEDULE_MESSAGE_FILE.write_text("50")   # так файл выглядел до правки
    await sched.update_now()
    sched.bot.pin_chat_message.assert_awaited_once()
    await ps.PinnedScheduleScheduler(sched.bot).update_now()
    sched.bot.pin_chat_message.assert_awaited_once()


async def test_owner_unreachable_is_not_fatal(sched):
    sched.bot.pin_chat_message.side_effect = DENIED

    async def send(chat_id, *a, **kw):
        if chat_id == OWNER:
            raise DENIED
        return SimpleNamespace(message_id=50)
    sched.bot.send_message.side_effect = send
    await sched.update_now()
    assert ps._load_pinned_id(ps.PINNED_SCHEDULE_MESSAGE_FILE) == 50


@pytest.mark.asyncio
async def test_unknown_schedule_keeps_pin(monkeypatch, tmp_path):
    """Расписание ещё ни разу не скачалось: это не «пар нет», закреп остаётся."""
    path = tmp_path / "id.txt"
    path.write_text("5 pinned")
    monkeypatch.setattr(ps, "PINNED_SCHEDULE_MESSAGE_FILE", path)
    monkeypatch.setattr(ps, "_build_pinned_text", lambda: None)
    monkeypatch.setattr(ps.schedule_service, "known_groups", frozenset({""}))
    bot = AsyncMock()
    await ps.PinnedScheduleScheduler(bot).update_now()
    bot.delete_message.assert_not_called()
    assert path.read_text() == "5 pinned"
