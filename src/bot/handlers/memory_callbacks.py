"""Колбэки памяти (mem:*): подтверждение «Забыть» / «Оставить»."""
import logging
import time

from aiogram.types import CallbackQuery

from src.bot.services.memory.store import memory_store
from src.config.settings import CHAT_ID

logger = logging.getLogger(__name__)


async def on_memory_callback(query: CallbackQuery) -> None:
    parts = (query.data or "").split(":")
    if (len(parts) != 4 or not parts[2].isdigit() or parts[1] not in ("del", "keep")
            or query.message is None or query.message.chat.id != CHAT_ID):
        await query.answer()
        return
    action, fact_id, asked_id = parts[1], int(parts[2]), parts[3]
    user_id = query.from_user.id
    if str(user_id) != asked_id:
        await query.answer("Это чужая память, решать не вам", show_alert=True)
        return

    if action == "keep":
        text = "Ладно, помню дальше."
    # Чей факт, проверяет хранилище: callback_data можно подделать.
    elif await memory_store.set_own_fact(user_id, "", "forget", None, fact_id, int(time.time())):
        text = "Забыл."
    else:
        await query.answer("Уже нечего забывать", show_alert=True)
        return
    try:
        await query.message.edit_text(text)
    except Exception as exc:  # noqa: BLE001
        logger.debug("память: вопрос не обновлён: %s", exc)
    await query.answer()
