"""Тулы памяти беседы: правка памяти о себе и поиск по темам."""
import time
from datetime import datetime
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from src.bot.services.memory.collector import member_name, roster
from src.bot.services.memory.matching import find_mentioned
from src.bot.services.memory.store import RawMessage, Subject, memory_store
from src.bot.tools.registry import ToolRegistry, ToolSpec
from src.core.emoji import E
from src.config.settings import CHAT_ID, MEMORY_ENABLED, MEMORY_EXCLUDE_IDS, TIMEZONE

MAX_FACT_CHARS = 300
MAX_POST_CHARS = 3500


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


def _post(m: RawMessage) -> dict:
    link = "нет: пост из прежней беседы"
    if m.thread_id:
        link = f"https://t.me/c/{str(CHAT_ID).removeprefix('-100')}/{m.thread_id}/{m.message_id}"
    return {
        "date": datetime.fromtimestamp(m.ts, TIMEZONE).strftime("%d.%m.%Y"),
        "topic": m.topic,
        "author": m.name,
        "text": m.text if len(m.text) <= MAX_POST_CHARS else m.text[:MAX_POST_CHARS] + "…",
        "link": link,
    }


async def search_topics(words: list[str] | None = None, *, tool_context: dict, **_ignored) -> dict:
    if not tool_context.get("is_group_main"):
        return {"error": "chat_only"}
    found = await memory_store.search_posts([w for w in words or [] if isinstance(w, str)])
    return {
        "today": datetime.now(TIMEZONE).strftime("%d.%m.%Y"),
        "posts": [_post(m) for m in found],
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

SEARCH_TOPICS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search_topics",
        "description": (
            "Ищет по темам беседы: объявления (оплата, документы, сборы) и темы предметов — преподаватель, его "
            "контакты, ссылка на курс, за что ставят оценку, как проходит защита и экзамен, файлы и записи; тема "
            "«Архив» — предметы прошлых семестров. Вызывай на «когда оплата за семестр», «как сдавать <предмет>», "
            "«какая почта у препода», «где запись». Ответь на сам вопрос в 1–3 предложениях и дай link того "
            "самого поста, откуда взят ответ (нет ссылки — ответь без неё, чужую не подставляй): остальное прочтут "
            "там, весь пост не пересказывай. Если важно, когда это написано, назови дату. "
            "Объявление не из текущего семестра — скажи, что так было тогда-то, и посоветуй уточнить: старую "
            "дату за нынешнюю не выдавай. Ничего не нашлось — так и скажи, не придумывай."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "words": {
                    "type": "array", "items": {"type": "string"},
                    "description": "2–5 основ слов без окончаний, с синонимами: [\"оплат\", \"семестр\", \"квитанц\"], [\"верстк\", \"защит\"].",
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
        registry.register("search_topics", ToolSpec(schema=SEARCH_TOPICS_SCHEMA, func=search_topics))
    return registry
