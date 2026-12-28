"""Отправка поздравлений: сбой по одному имениннику не ломает остальных и виден владельцу."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

import src.bot.scheduler.birthday_scheduler as bsched
from src.bot.scheduler.birthday_scheduler import BirthdayScheduler
from src.models.user import User

_M = SendMessage(chat_id=1, text="x")


def _u(uid):
    return User.from_dict({"name": f"U{uid}", "birthday": "1.1", "user_id": uid,
                           "dm_state": "reachable", "subscribed": True})


@pytest.fixture
def sched(monkeypatch, tmp_path):
    s = BirthdayScheduler(AsyncMock())
    s._probe_delay = 0
    s.last_greeting_file = tmp_path / "last.txt"
    s.notify = AsyncMock()
    monkeypatch.setattr(bsched, "notify_owner_error", s.notify)
    monkeypatch.setattr(bsched, "today_mmdd", lambda tz: "1.1")
    return s


def _generated(monkeypatch, greetings, failed=()):
    gen = AsyncMock(return_value=(list(greetings), [], list(failed)))
    monkeypatch.setattr(bsched.birthday_service, "generate_birthday_messages", gen)
    return gen


async def test_generation_failure_reported_and_others_greeted(sched, monkeypatch):
    _generated(monkeypatch, [(_u(1), "ура")], [(_u(2), RuntimeError("api"))])

    assert await sched._send_birthday_greeting([_u(1), _u(2)]) is True

    assert sched.bot.send_message.await_count == 1
    assert sched.notify.await_args.kwargs["tg_id"] == 2
    assert sched._get_last_greeting_date() == "1.1"


async def test_all_failed_keeps_date_unsaved(sched, monkeypatch):
    """Никого не поздравили — дату не сохраняем, чтобы рестарт попробовал снова."""
    _generated(monkeypatch, [], [(_u(1), RuntimeError("api"))])

    assert await sched._send_birthday_greeting([_u(1)]) is False

    assert sched.notify.await_count == 1
    assert sched._get_last_greeting_date() == ""


async def test_send_failure_does_not_block_next_greeting(sched, monkeypatch):
    _generated(monkeypatch, [(_u(1), "раз"), (_u(2), "два")])
    sched.bot.send_message.side_effect = [TelegramBadRequest(_M, "can't parse"), None]

    assert await sched._send_birthday_greeting([_u(1), _u(2)]) is True

    assert sched.bot.send_message.await_count == 2
    assert sched.notify.await_args.kwargs["tg_id"] == 1


async def test_parallel_checks_greet_once(sched, monkeypatch):
    """Стартовая и ежедневная проверки пересеклись — поздравление одно."""
    async def slow(users):
        await asyncio.sleep(0.01)
        return [(users[0], "ура")], [], []
    monkeypatch.setattr(bsched.birthday_service, "generate_birthday_messages", slow)

    results = await asyncio.gather(sched._send_birthday_greeting([_u(1)]),
                                   sched._send_birthday_greeting([_u(1)]))

    assert sorted(results) == [False, True]
    assert sched.bot.send_message.await_count == 1
