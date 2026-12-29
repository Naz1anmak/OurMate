"""Сохраняет сообщения основной беседы для ночного анализа."""
import logging

from aiogram.types import Message

from src.bot.services.birthday_service import birthday_service
from src.bot.services.memory.store import RawMessage, memory_store
from src.config.settings import ANNOUNCEMENTS_TOPIC_ID, CHAT_ID, MEMORY_ENABLED, MEMORY_EXCLUDE_IDS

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
    text = message.text or message.caption
    if not MEMORY_ENABLED or message.chat.id != CHAT_ID or not text:
        return
    try:
        await memory_store.edit_message(message.message_id, _marked(message, text))
    except Exception:  # noqa: BLE001
        logger.exception("память: правка сообщения не сохранена")


def _marked(message: Message, text: str) -> str:
    # Без пометки чужие слова припишутся тому, кто переслал.
    return f"[переслано] {text}" if message.forward_origin else text


async def collect(message: Message) -> None:
    """Никогда не бросает исключений: сбой памяти не должен мешать боту отвечать."""
    if not MEMORY_ENABLED or message.chat.id != CHAT_ID:
        return
    text = message.text or message.caption
    user = message.from_user
    if not text or user is None:
        return

    in_topic = bool(message.is_topic_message)
    is_announcement = in_topic and message.message_thread_id == ANNOUNCEMENTS_TOPIC_ID
    if not is_announcement and (in_topic or user.is_bot or message.sender_chat or user.id in MEMORY_EXCLUDE_IDS):
        return

    reply = message.reply_to_message
    raw = RawMessage(
        message_id=message.message_id,
        ts=int(message.date.timestamp()),
        user_id=user.id,
        name=member_name(user.id, user.full_name),
        text=_marked(message, text),
        reply_to_id=reply.message_id if reply else None,
    )
    try:
        if is_announcement:
            await memory_store.save_announcement(raw)
        else:
            await memory_store.save_message(raw)
    except Exception:  # noqa: BLE001
        logger.exception("память: сообщение не сохранено")
