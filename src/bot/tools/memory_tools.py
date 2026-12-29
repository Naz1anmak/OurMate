"""Тулы памяти беседы: правка памяти о себе и поиск по объявлениям."""
import time
from datetime import datetime
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from src.bot.services.memory.collector import member_name, roster
from src.bot.services.memory.matching import find_mentioned
from src.bot.services.memory.store import Subject, memory_store
from src.bot.tools.registry import ToolRegistry, ToolSpec
from src.core.emoji import E
from src.config.settings import ANNOUNCEMENTS_TOPIC_ID, MEMORY_ENABLED, MEMORY_EXCLUDE_IDS, TIMEZONE

MAX_FACT_CHARS = 300


def _forget_keyboard(fact_id: int, user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=f"{E.CHECK} Забыть", callback_data=f"mem:del:{fact_id}:{user_id}", style="success"),
        InlineKeyboardButton(text=f"{E.CROSS} Оставить", callback_data=f"mem:keep:{fact_id}:{user_id}",
                             style="danger"),
    ]])


async def _ask_to_forget(user_id: int, fact_id: int, tool_context: dict) -> dict:
    """«Забудь» могли сказать в шутку, поэтому стирает кнопка, а не модель."""
    own = [s.id for s in await memory_store.subjects() if s.user_id == user_id]
    fact = next((f for f in await memory_store.facts(own, ("active", "disputed")) if f.id == fact_id), None)
    if fact is None:
        return {"error": "not_found"}
    await tool_context["bot"].send_message(
        tool_context["chat_id"], f"{E.CROSS} Забыть это?\n«{escape(fact.text)}»", parse_mode="HTML",
        reply_markup=_forget_keyboard(fact_id, user_id), reply_to_message_id=tool_context.get("command_message_id"))
    return {"ok": True, "_silent": True, "_context_note": "[предложено забыть факт о собеседнике, ждёт кнопки]"}


async def update_my_memory(action: str = "", text: str | None = None, fact_id: int | None = None,
                           *, tool_context: dict, **_ignored) -> dict:
    """Чья это память, решает апдейт, а не модель: чужую запись так не изменить."""
    if not tool_context.get("is_group_main"):
        return {"error": "chat_only"}
    user_id = tool_context["user_id"]
    if user_id in MEMORY_EXCLUDE_IDS:
        return {"error": "excluded"}

    if action == "list":
        own = [s.id for s in await memory_store.subjects() if s.user_id == user_id]
        facts = await memory_store.facts(own, ("active", "disputed"))
        return {"facts": [{"fact_id": f.id, "text": f.text} for f in facts]}

    text = " ".join(text.split()) if isinstance(text, str) else ""
    needs_text, needs_id = action in ("add", "update"), action in ("update", "forget")
    if (not (needs_text or needs_id) or (needs_text and not 0 < len(text) <= MAX_FACT_CHARS)
            or (needs_id and not isinstance(fact_id, int))):
        return {"error": "bad_arguments"}

    if action == "forget":
        return await _ask_to_forget(user_id, fact_id, tool_context)

    others = [Subject(0, "member", name, [], other) for other, name in roster().items() if other != user_id]
    if needs_text and find_mentioned(text, others):
        return {"error": "about_others"}

    name = member_name(user_id, tool_context.get("first_name") or tool_context.get("username") or "Участник")
    done = await memory_store.set_own_fact(user_id, name, action, text, fact_id, int(time.time()))
    return {"ok": True} if done else {"error": "not_found"}


async def search_announcements(words: list[str] | None = None, *, tool_context: dict, **_ignored) -> dict:
    if not tool_context.get("is_group_main"):
        return {"error": "chat_only"}
    found = await memory_store.search_announcements([w for w in words or [] if isinstance(w, str)])
    return {
        "today": datetime.now(TIMEZONE).strftime("%d.%m.%Y"),
        "announcements": [{
            "date": datetime.fromtimestamp(m.ts, TIMEZONE).strftime("%d.%m.%Y"),
            "author": m.name,
            "text": m.text,
        } for m in found],
    }


UPDATE_MY_MEMORY_SCHEMA = {
    "type": "function",
    "function": {
        "name": "update_my_memory",
        "description": (
            "Меняет то, что бот помнит о самом собеседнике. Вызывай, только когда он прямо просит запомнить, "
            "исправить или забыть что-то О СЕБЕ. О других людях память так не меняется: ответь, что учтёшь, "
            "если чат подтвердит. Не сохраняй здоровье, личную жизнь, деньги, адреса, телефоны, религию и "
            "слова о войне: вежливо откажись. На forget бот сам покажет кнопки подтверждения. Для update и forget нужен "
            "номер записи: если его не видно среди известного о собеседнике, сначала вызови list. "
            "Ошибка about_others — в тексте назван другой участник, такое не сохраняется. Ошибка chat_only — память работает только в основной беседе."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "add", "update", "forget"]},
                "text": {"type": "string", "description": "Факт в третьем лице, до 300 символов. Для add и update."},
                "fact_id": {"type": "integer", "description": "Номер записи (#5 → 5). Для update и forget."},
            },
            "required": ["action"],
        },
    },
}

SEARCH_ANNOUNCEMENTS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search_announcements",
        "description": (
            "Ищет по объявлениям беседы за всё время: оплата, документы, сборы, собрания, практика. Вызывай на "
            "вопросы вроде «когда оплата за семестр». Всегда называй дату объявления. Если оно не из текущего "
            "семестра, скажи, что так было тогда-то, и посоветуй уточнить: старую дату за нынешнюю не выдавай."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "words": {
                    "type": "array", "items": {"type": "string"},
                    "description": "2–5 основ слов без окончаний, с синонимами: [\"оплат\", \"семестр\", \"квитанц\"].",
                },
            },
            "required": ["words"],
        },
    },
}


def build_memory_registry() -> ToolRegistry:
    registry = ToolRegistry()
    if MEMORY_ENABLED:
        registry.register("update_my_memory", ToolSpec(schema=UPDATE_MY_MEMORY_SCHEMA, func=update_my_memory))
        if ANNOUNCEMENTS_TOPIC_ID:
            registry.register("search_announcements",
                              ToolSpec(schema=SEARCH_ANNOUNCEMENTS_SCHEMA, func=search_announcements))
    return registry
