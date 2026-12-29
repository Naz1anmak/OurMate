"""Уведомление владельцу о /start не ломается об имя с символами разметки."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import src.bot.handlers.commands as commands


async def test_name_is_escaped(monkeypatch):
    monkeypatch.setattr(commands.birthday_service, "users", [])
    message = AsyncMock()
    message.from_user = SimpleNamespace(id=-1, username="u", full_name="<b>A & B")
    await commands.cmd_start(message)
    text = message.bot.send_message.await_args.args[1]
    assert "От: &lt;b&gt;A &amp; B @u" in text
