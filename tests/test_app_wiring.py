"""Диспетчер доводит AppContext до хендлеров: апдейт идёт через настоящий Dispatcher."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import CallbackQuery, Chat, Message, Update, User

import src.bot.handlers as handlers
import src.bot.handlers.chat as chat
import src.bot.handlers.reminder_callbacks as reminder_callbacks


class _OfflineSession(BaseSession):
    async def make_request(self, bot, method, timeout=None):
        return True

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def close(self):
        pass


def _dispatcher(app):
    dp = Dispatcher()
    handlers.register_handlers(dp)
    dp["app"] = app
    return dp


BOT = Bot("1:test", session=_OfflineSession())
USER = User(id=7, is_bot=False, first_name="U")
MESSAGE = Message(message_id=1, date=datetime.now(), chat=Chat(id=7, type="private"), from_user=USER, text="вопрос")


async def test_text_reaches_llm_with_registry(monkeypatch):
    private = AsyncMock()
    monkeypatch.setattr(chat, "handle_private_chat", private)
    monkeypatch.setattr(chat, "get_cached_bot_identity",
                        AsyncMock(return_value=(SimpleNamespace(id=1, username="b"), "@b")))
    app = SimpleNamespace(tool_registry=object())
    await _dispatcher(app).feed_update(BOT, Update(update_id=1, message=MESSAGE))
    assert private.await_args.args[-1] is app.tool_registry


async def test_callback_reaches_reminder_scheduler(monkeypatch):
    store = AsyncMock()
    store.get.return_value = {"id": 5, "status": "pending", "author_id": 7, "fire_at": "2026-06-10T10:00:00+03:00"}
    monkeypatch.setattr(reminder_callbacks, "reminder_store", store)
    app = SimpleNamespace(reminder_scheduler=MagicMock())
    query = CallbackQuery(id="1", from_user=USER, chat_instance="1", data="rem:del:5", message=MESSAGE)
    await _dispatcher(app).feed_update(BOT, Update(update_id=2, callback_query=query))
    app.reminder_scheduler.unschedule.assert_called_once_with(5)
