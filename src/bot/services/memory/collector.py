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

    if message.forward_origin:
        text = f"[переслано] {text}"  # иначе чужие слова припишутся тому, кто переслал
    reply = message.reply_to_message
    raw = RawMessage(
        message_id=message.message_id,
        ts=int(message.date.timestamp()),
        user_id=user.id,
        name=member_name(user.id, user.full_name),
        text=text,
        reply_to_id=reply.message_id if reply else None,
    )
    try:
        if is_announcement:
            await memory_store.save_announcement(raw)
        else:
            await memory_store.save_message(raw)
    except Exception:  # noqa: BLE001
        logger.exception("память: сообщение не сохранено")
