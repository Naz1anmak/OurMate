# Пакет handlers содержит обработчики сообщений Telegram бота
# chat.py - обработка обычных сообщений и упоминаний
# commands.py - обработка команд бота (/start, /help и т.д.)
# chat_member.py - апдейты участников беседы (выход/исключение → чистка пинг-листа)
from aiogram import F

from src.bot.handlers.commands import register_command_handlers
from src.bot.handlers.chat import register_chat_handlers
from src.bot.handlers.chat_member import register_chat_member_handlers
from src.bot.handlers.memory_callbacks import on_memory_callback
from src.bot.handlers.notes_callbacks import on_notes_callback
from src.bot.handlers.ping_callbacks import on_ping_callback
from src.bot.handlers.reminder_callbacks import on_reminder_callback

def register_handlers(dp):
    """
    Регистрирует все обработчики в диспетчере.

    Args:
        dp: Диспетчер aiogram
    """
    register_command_handlers(dp)
    register_chat_member_handlers(dp)
    register_chat_handlers(dp)
    dp.callback_query.register(on_reminder_callback, F.data.startswith("rem:"))
    dp.callback_query.register(on_ping_callback, F.data.startswith("ping:"))
    dp.callback_query.register(on_notes_callback, F.data.startswith("list:"))
    dp.callback_query.register(on_memory_callback, F.data.startswith("mem:"))
