"""Сохраняет сообщения основной беседы для ночного анализа."""
import logging

from aiogram.types import Message

from src.bot.services.birthday_service import birthday_service
from src.bot.services.memory.store import RawMessage, memory_store
from src.config.settings import CHAT_ID, MEMORY_ENABLED, MEMORY_EXCLUDE_IDS

logger = logging.getLogger(__name__)


def member_name(user_id: int, fallback: str) -> str:
    """Имя и фамилия из списка группы, для остальных — имя из Telegram."""
    for user in birthday_service.users:
        if user.user_id == user_id:
            return f"{user.get_first_name()} {user.last_name}".strip()
    return fallback


def roster() -> dict[int, str]:
    """Люди из списка группы, о которых можно помнить: user_id → имя и фамилия."""
    return {u.user_id: member_name(u.user_id, u.name) for u in birthday_service.users
            if u.user_id and u.user_id not in MEMORY_EXCLUDE_IDS}


async def collect_edit(message: Message) -> None:
    """Память хранит исправленный текст."""
    if not MEMORY_ENABLED or message.chat.id != CHAT_ID or not (text := _content(message)):
        return
    try:
        await memory_store.edit_message(message.message_id, text)
    except Exception:  # noqa: BLE001
        logger.exception("память: правка сообщения не сохранена")


def _content(message: Message) -> str:
    text = message.text or message.caption or ""
    if message.is_topic_message:
        return with_file(text, getattr(message.document or message.video, "file_name", None))
    # Самого фото бот не видит, но должен знать, что речь о нём.
    if getattr(message, "photo", None):
        text = f"[фото] {text}".strip()
    # Без пометки чужие слова припишутся тому, кто переслал.
    return f"[переслано] {text}" if text and message.forward_origin else text


def with_file(text: str, file_name: str | None) -> str:
    """В темах файл часто выкладывают без подписи: по названию его можно найти."""
    return "\n".join(part for part in (text, f"[файл: {file_name}]" if file_name else "") if part)


def _topic_name(message: Message) -> str:
    # Пост в теме приходит как ответ на служебное сообщение о её создании.
    created = getattr(message.reply_to_message, "forum_topic_created", None)
    return created.name if created else ""


async def collect(message: Message) -> None:
    """Никогда не бросает исключений: сбой памяти не должен мешать боту отвечать."""
    if not MEMORY_ENABLED or message.chat.id != CHAT_ID:
        return
    text = _content(message)
    user = message.from_user
    if not text or user is None or user.is_bot:
        return

    in_topic = bool(message.is_topic_message)
    if not in_topic and (message.sender_chat or user.id in MEMORY_EXCLUDE_IDS):
        return

    reply = message.reply_to_message
    raw = RawMessage(
        message_id=message.message_id,
        ts=int(message.date.timestamp()),
        user_id=user.id,
        name=member_name(user.id, user.full_name),
        text=text,
        reply_to_id=reply.message_id if reply else None,
        topic=_topic_name(message),
        thread_id=message.message_thread_id if in_topic else None,
    )
    try:
        if in_topic:
            await memory_store.save_post(raw)
        else:
            await memory_store.save_message(raw)
    except Exception:  # noqa: BLE001
        logger.exception("память: сообщение не сохранено")
