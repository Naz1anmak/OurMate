"""Согласие на поздравления меняют только «отписаться»/«подписаться», обычное общение — нет."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import src.bot.handlers.chat as chat
import src.bot.handlers.commands as commands
from src.bot.handlers.chat_commands import handle_subscription_command
from src.bot.services.birthday_service import birthday_service
from src.models.user import DmState, User


@pytest.fixture
def user(monkeypatch):
    u = User.from_dict({"name": "Иван Иванович", "birthday": "1.1", "user_id": 7,
                        "dm_state": "never_started", "subscribed": True})
    monkeypatch.setattr(birthday_service, "users", [u])
    monkeypatch.setattr(birthday_service, "save_users", lambda: None)
    return u


def _message(text):
    m = AsyncMock()
    m.text = text
    m.chat = SimpleNamespace(type="private", id=7)
    m.from_user = SimpleNamespace(id=7, username="u7", full_name="U7")
    return m


async def test_unsubscribe_then_subscribe(user):
    assert await handle_subscription_command(_message("отписаться"), "отписаться") is True
    assert user.subscribed is False
    assert await handle_subscription_command(_message("подписаться"), "подписаться") is True
    assert user.subscribed is True


async def test_other_text_is_not_handled(user):
    assert await handle_subscription_command(_message("привет"), "привет") is False


async def test_start_keeps_unsubscribed(user):
    user.subscribed = False
    await commands.cmd_start(_message("/start"))
    assert user.dm_state == DmState.REACHABLE
    assert user.subscribed is False


async def test_private_message_keeps_unsubscribed(user, monkeypatch):
    class Stop(Exception):
        pass
    # Дальше отметки о доступности идти не нужно — обрываем обработку.
    monkeypatch.setattr(chat, "get_cached_bot_identity", AsyncMock(side_effect=Stop))
    monkeypatch.setattr(chat, "get_cached_bot_info", lambda: None)
    user.subscribed = False
    try:
        await chat.on_mention_or_reply(_message("привет"), app=None)
    except Stop:
        pass
    assert user.dm_state == DmState.REACHABLE
    assert user.subscribed is False
