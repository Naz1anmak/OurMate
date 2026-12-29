"""Влезание в разговор: ждёт паузу, спрашивает судью и отправляет реплику."""
import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime

from aiogram import Bot
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import DeleteMessage, EditMessageText
from aiogram.types import Message, ReactionTypeEmoji

from src.bot.services.context_service import context_service
from src.bot.services.interject.judge import (
    BOT_ID, MAX_AGE, READ_TOOLS, Verdict, addressed, find_answer, fits, judge, rate,
)
from src.bot.services.llm_service import request_json, stream_with_tools
from src.bot.services.memory.store import MemoryStore, RawMessage, memory_store
from src.bot.tools.registry import ToolRegistry
from src.config.settings import (
    CHAT_ID, INTERJECT_ENABLED, INTERJECT_MAX_CHECKS, INTERJECT_THRESHOLD, MEMORY_ENABLED, MEMORY_EXCLUDE_IDS,
    TIMEZONE,
)
from src.utils.render_utils import render_html_with_code
from src.utils.telegram_cache import get_cached_bot_identity

logger = logging.getLogger(__name__)

# Мысль часто пишут несколькими сообщениями: ждём тишины, но в живом споре не дольше MAX_WAIT.
PAUSE = 60
MAX_WAIT = 300
# Столько новых сообщений за время раздумий — момент для шутки ушёл.
STALE_AFTER = 3
OWN_MESSAGES = 50


class OwnMessages(BaseRequestMiddleware):
    """Запоминает, что бот сам писал в беседу: свои сообщения Telegram ему не присылает."""

    def __init__(self) -> None:
        self._messages: OrderedDict[int, RawMessage] = OrderedDict()

    async def __call__(self, make_request, bot, method):
        result = await make_request(bot, method)
        try:
            self._remember(method, result)
        except Exception:  # noqa: BLE001 — сообщение уже отправлено, терять его из-за учёта нельзя
            logger.exception("влезание: своё сообщение не запомнено")
        return result

    def _remember(self, method, result) -> None:
        if isinstance(method, DeleteMessage) and method.chat_id == CHAT_ID:
            self._messages.pop(method.message_id, None)
        if not isinstance(result, Message) or result.chat.id != CHAT_ID or result.is_topic_message:
            return
        text = result.text or result.caption or ("[голосовое]" if result.voice else "")
        if not text or (isinstance(method, EditMessageText) and result.message_id not in self._messages):
            return
        reply = result.reply_to_message
        self._messages[result.message_id] = RawMessage(
            result.message_id, int(result.date.timestamp()), BOT_ID, "бот", text, reply.message_id if reply else None)
        while len(self._messages) > OWN_MESSAGES:
            self._messages.popitem(last=False)

    def link(self, message_id: int, reply_to_id: int) -> None:
        """Запоминает, на что бот ответил сообщением без реплая."""
        if message := self._messages.get(message_id):
            self._messages[message_id] = replace(message, reply_to_id=reply_to_id)

    def since(self, ts: int) -> list[RawMessage]:
        return [m for m in self._messages.values() if m.ts >= ts]


class Interjector:
    def __init__(self, bot: Bot, registry: ToolRegistry, own: OwnMessages, store: MemoryStore = memory_store,
                 llm: Callable[[str, str], Awaitable[str]] = request_json, llm_tools=stream_with_tools,
                 pause: float = PAUSE, max_wait: float = MAX_WAIT) -> None:
        self.bot = bot
        self.registry = ToolRegistry()
        for name, spec in registry.items():
            if name in READ_TOOLS:
                self.registry.register(name, spec)
        self.own = own
        self.store = store
        self._llm = llm
        self._llm_tools = llm_tools
        self._pause = pause
        self._max_wait = max_wait
        self._new: list[int] = []
        self._first = self._last = 0.0
        self._task: asyncio.Task | None = None
        self._day = ""
        self._checks = 0

    def notice(self, message: Message) -> None:
        """Обычное сообщение беседы, адресованное не боту."""
        user = message.from_user
        if (message.chat.id != CHAT_ID or message.is_topic_message or message.sender_chat
                or user is None or user.is_bot or user.id in MEMORY_EXCLUDE_IDS):
            return
        if not (message.text or message.caption or message.photo):
            return
        self._last = time.monotonic()
        if not self._new:
            self._first = self._last
        self._new.append(message.message_id)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        while self._new:
            while (left := min(self._last + self._pause, self._first + self._max_wait) - time.monotonic()) > 0:
                await asyncio.sleep(left)
            new_ids, self._new = frozenset(self._new), []
            if not self._allowed():
                continue
            try:
                await self._consider(new_ids)
            except Exception:  # noqa: BLE001 — никто не ждёт ответа, поэтому при сбое просто молчим
                logger.exception("влезание: проверка не удалась")

    def _allowed(self) -> bool:
        today = datetime.now(TIMEZONE).date().isoformat()
        if today != self._day:
            self._day, self._checks = today, 0
        self._checks += 1
        if self._checks == INTERJECT_MAX_CHECKS + 1:
            logger.warning("влезание: %s проверок за сутки, до завтра молчу", INTERJECT_MAX_CHECKS)
        return self._checks <= INTERJECT_MAX_CHECKS

    async def _messages(self) -> list[RawMessage]:
        since = int(time.time()) - MAX_AGE
        return sorted(await self.store.recent(since) + self.own.since(since), key=lambda m: (m.ts, m.message_id))

    async def _consider(self, new_ids: frozenset[int]) -> None:
        messages = await self._messages()
        new_ids &= {m.message_id for m in messages}
        if not new_ids:
            return
        verdict = await judge(messages, new_ids, self._llm)
        text, note = await self._reply_for(messages, new_ids, verdict)
        logger.info("влезание: %s%s, %s | %s | %s", verdict.action, note, "отправляю" if text else "молчу",
                    text or verdict.reply, verdict.why)
        if verdict.action == "react":
            logger.info("влезание: реакция %s на [%s]", verdict.reaction, verdict.message_id)
            await self.bot.set_message_reaction(
                CHAT_ID, verdict.message_id, reaction=[ReactionTypeEmoji(emoji=verdict.reaction)])
        if text:
            await self._send(next(m for m in messages if m.message_id == verdict.message_id), text)

    async def _reply_for(self, messages: list[RawMessage], new_ids: frozenset[int],
                         verdict: Verdict) -> tuple[str | None, str]:
        """Текст, который уйдёт в чат, или None, и пометка для лога."""
        if verdict.action in ("silent", "react"):
            return None, ""
        if verdict.action == "question":
            answer = await find_answer(messages, new_ids, verdict.message_id, self.registry, self._llm_tools, {
                "schedule_allowed": True, "allow_refresh": False, "chat_id": CHAT_ID, "user_id": 0,
                "is_group": True, "is_group_main": True, "bot": self.bot})
            if answer and not await fits(
                    await self._messages(), verdict.message_id, answer, self._llm):
                return None, f" (не подошёл ответ: {answer})"
            return answer, ""
        note = ""
        bot_info, _ = await get_cached_bot_identity(self.bot)
        # Обращение, которого не было, — обычная реплика без приглашения: пусть пройдёт оценку как шутка.
        if verdict.action == "joke" or not addressed(messages, verdict.message_id, bot_info.full_name):
            score = await rate(messages, verdict, self._llm)
            note = f" {score}"
            if score < INTERJECT_THRESHOLD:
                return None, note
        if len(self._new) >= STALE_AFTER:
            return None, f"{note} (разговор ушёл)"
        return verdict.reply, note

    async def _send(self, target: RawMessage, text: str) -> None:
        # Без реплая: свой человек в чате просто пишет.
        sent = await self.bot.send_message(
            CHAT_ID, render_html_with_code(text), parse_mode="HTML", disable_web_page_preview=True)
        self.own.link(sent.message_id, target.message_id)
        # Чтобы бот понимал, о чём речь, если ему ответят на эту реплику.
        context_service.save_context(CHAT_ID, f"{target.name}: {target.text}", text)


def build_interjector(bot: Bot, registry: ToolRegistry) -> Interjector | None:
    if not INTERJECT_ENABLED:
        return None
    if not MEMORY_ENABLED:
        logger.warning("Влезание в разговор не работает без памяти (MEMORY_ENABLED=false)")
        return None
    own = OwnMessages()
    bot.session.middleware(own)
    logger.info("Влезание в разговор включено, порог %s", INTERJECT_THRESHOLD)
    return Interjector(bot, registry, own)
