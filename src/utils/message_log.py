"""Единая подпись сообщения в логах: «GR; От @nick (Имя): …».

По меткам «GR; » и «PM; » команда `logs` отбирает пользовательские события.
"""
from aiogram.types import Message


def chat_tag(message: Message) -> str:
    """GR — беседа, PM — личные сообщения."""
    return "GR" if message.chat.type in ("group", "supergroup") else "PM"


def sender_label(message: Message) -> str:
    """«@nick (Имя)», без ника — имя. У сообщений от имени канала автора нет."""
    user = message.from_user
    if user is None:
        return "?"
    name = user.full_name or str(user.id)
    return f"@{user.username} ({name})" if user.username else name
