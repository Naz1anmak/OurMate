"""Решение, вступать ли в разговор: оценка момента и поиск точного ответа."""
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from src.bot.services.interject.prompt import ANSWER_RULES, CHECK_RULES, CRITIC_RULES, JUDGE_RULES
from src.bot.services.memory.context import build_memory_note
from src.bot.services.memory.store import RawMessage
from src.bot.tools.registry import ToolRegistry, run_tool_loop
from src.config.settings import CHAT_ID, PROMPT_TEMPLATE_CHAT, TIMEZONE
from src.core.emoji import REACTIONS

logger = logging.getLogger(__name__)

SILENT = "[silent]"
# Автор реплик самого бота в окне.
BOT_ID = 0
WINDOW = 40
CRITIC_WINDOW = 8
MAX_AGE = 36 * 3600
MAX_TEXT = 600
MAX_REPLY_CHARS = 300
# Сколько после реплики бота разговор ещё может быть обращён к нему.
TALK_WITH_BOT = 20 * 60
ACTIONS = frozenset({"silent", "joke", "to_bot", "question", "react"})
# Влезая, бот только читает: менять списки и напоминания без просьбы нельзя.
READ_TOOLS = frozenset({"get_schedule", "find_classes_by_subject", "search_topics"})


@dataclass(frozen=True)
class Verdict:
    action: str = "silent"
    message_id: int | None = None
    reply: str = ""
    why: str = ""
    reaction: str = ""


def window(messages: Sequence[RawMessage]) -> list[RawMessage]:
    """Последние сообщения, из которых складывается разговор."""
    recent = list(messages)[-WINDOW:]
    return [m for m in recent if m.ts >= recent[-1].ts - MAX_AGE]


def render(messages: Sequence[RawMessage], new_ids: frozenset[int]) -> str:
    lines, day, split = [], None, False
    for m in messages:
        when = datetime.fromtimestamp(m.ts, TIMEZONE)
        if when.date() != day:
            day = when.date()
            lines.append(f"— {when:%d.%m.%Y} —")
        if m.message_id in new_ids and not split:
            split = True
            lines.append("===== НОВОЕ =====")
        reply = f", ответ на [{m.reply_to_id}]" if m.reply_to_id else ""
        name = "ТЫ" if m.user_id == BOT_ID else m.name
        lines.append(f"[{m.message_id}] {name} ({when:%H:%M}{reply}): {' '.join(m.text.split())[:MAX_TEXT]}")
    return "\n".join(lines)


def parse_verdict(raw: str, new_ids: frozenset[int]) -> Verdict:
    """Всё непонятное — молчание: ошибка модели не должна превращаться в сообщение."""
    try:
        data = json.loads(raw)
        action, message_id = data["action"], data.get("message_id")
        reply = " ".join(str(data.get("reply") or "").split())
        # Telegram не принимает реакцию с вариационным селектором, а модель его часто добавляет.
        reaction = str(data.get("reaction") or "").replace("\ufe0f", "")
        reaction = reaction if reaction in REACTIONS else ""
        valid = (action in ACTIONS and message_id in new_ids and (action == "question" or (action == "react" and reaction) or 0 < len(reply) <= MAX_REPLY_CHARS))
    except (ValueError, KeyError, TypeError, AttributeError):
        return Verdict(why="ответ модели не разобран")
    why = str(data.get("why") or "")[:200]
    return Verdict(action, message_id, reply, why, reaction) if valid else Verdict(why=why)


def _persona(now: datetime, *notes: str | None) -> str:
    return "\n\n".join(n for n in (PROMPT_TEMPLATE_CHAT, f"Сейчас {now:%d.%m.%Y %H:%M}.", *notes) if n)


async def _memory(messages: Sequence[RawMessage], new_ids: frozenset[int]) -> str | None:
    fresh = [m for m in messages if m.message_id in new_ids and m.user_id != BOT_ID]
    return await build_memory_note(CHAT_ID, "\n".join(f"{m.name}\n{m.text}" for m in fresh), [], limit=3000)


async def judge(messages: Sequence[RawMessage], new_ids: frozenset[int],
                llm: Callable[[str, str], Awaitable[str]]) -> Verdict:
    shown = window(messages)
    system = _persona(datetime.fromtimestamp(shown[-1].ts, TIMEZONE), await _memory(shown, new_ids), JUDGE_RULES)
    return parse_verdict(await llm(system, render(shown, new_ids)), new_ids)


def addressed(messages: Sequence[RawMessage], message_id: int, bot_name: str) -> bool:
    """Есть ли повод считать, что пишут боту: его назвали или он только что говорил сам.

    Модель, войдя в роль, принимает на свой счёт любое «ты» и любой вопрос преподавателю.
    """
    index, target = next((i, m) for i, m in enumerate(messages) if m.message_id == message_id)
    # Имя у бота может совпасть с именем участника, поэтому берём последнее слово: отчество или фамилию.
    names = [r"бот(?:а|у|ом|е|ик\w*|яра)?", *(re.escape(w.lower()) for w in bot_name.split()[-1:])]
    if re.search(rf"\b(?:{'|'.join(names)})\b", target.text.lower()):
        return True
    # Разговор — это когда бот кому-то ответил: поздравления и расписание он пишет всем, без реплая.
    return any(m.user_id == BOT_ID and m.reply_to_id and target.ts - m.ts <= TALK_WITH_BOT
               for m in messages[max(0, index - 5):index])


async def rate(messages: Sequence[RawMessage], verdict: Verdict, llm: Callable[[str, str], Awaitable[str]]) -> int:
    """Оценка шутки 0–100 отдельным запросом: своим шуткам модель почти всегда ставит высший балл."""
    target = next(m for m in messages if m.message_id == verdict.message_id)
    raw = await llm(CRITIC_RULES, f"РАЗГОВОР\n{render(list(messages)[-CRITIC_WINDOW:], frozenset())}\n\n"
                                  f"БОТ ОТВЕЧАЕТ НА: {target.name}: {target.text[:MAX_TEXT]}\nРЕПЛИКА БОТА: {verdict.reply}")
    try:
        return int(json.loads(raw)["score"])
    except (ValueError, KeyError, TypeError):
        return 0


async def fits(messages: Sequence[RawMessage], message_id: int, answer: str,
                       llm: Callable[[str, str], Awaitable[str]]) -> bool:
    raw = await llm(CHECK_RULES, f"{render(window(messages), frozenset())}\n\nВопрос — в сообщении [{message_id}]."
                                    f"\nОтвет бота: {answer}")
    try:
        return json.loads(raw)["send"] is True
    except (ValueError, KeyError, TypeError):
        return False


async def find_answer(messages: Sequence[RawMessage], new_ids: frozenset[int], message_id: int,
                      registry: ToolRegistry, llm_call, tool_context: dict) -> str | None:
    """Точный ответ на вопрос или None. Без найденных данных ответ не принимается, даже если модель его написала."""
    shown = window(messages)
    system = _persona(datetime.fromtimestamp(shown[-1].ts, TIMEZONE), ANSWER_RULES)
    result = await run_tool_loop(
        [{"role": "system", "content": system},
         {"role": "user", "content": f"{render(shown, new_ids)}\n\nВопрос — в сообщении [{message_id}]."}],
        tool_context, registry=registry, llm_call=llm_call, max_extra_rounds=2)
    text = (result.text or "").strip()
    # «<｜» — вызов тула, который модель написала текстом.
    if not text or SILENT in text or "<｜" in text or result.denial or not result.called_tools:
        return None
    return text
