"""Раз в сутки разбирает переписку беседы и обновляет память."""
import asyncio
import logging
import time

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from src.bot.handlers.errors import notify_owner_error
from src.bot.services.memory.analyzer import MemoryAnalyzer
from src.bot.services.memory.store import DAY, MemoryStore, memory_store
from src.config.settings import (
    MEMORY_ANALYZE_HOUR, MEMORY_ANALYZE_MINUTE, MEMORY_ENABLED, MEMORY_EXCLUDE_IDS, TIMEZONE,
)
from src.utils.telegram_cache import get_cached_bot_identity

logger = logging.getLogger(__name__)


class MemoryScheduler:
    def __init__(self, bot: Bot, analyzer: MemoryAnalyzer, store: MemoryStore) -> None:
        self.bot = bot
        self.analyzer = analyzer
        self.store = store
        self.scheduler = AsyncIOScheduler(
            timezone=TIMEZONE, job_defaults={"misfire_grace_time": 3600, "coalesce": True})
        self._lock = asyncio.Lock()
        self._catch_up: asyncio.Task | None = None

    async def start(self) -> None:
        await self.store.init()
        await self.store.forget_people(MEMORY_EXCLUDE_IDS)
        self.scheduler.add_job(self.run_once, CronTrigger(
            hour=MEMORY_ANALYZE_HOUR, minute=MEMORY_ANALYZE_MINUTE, timezone=TIMEZONE))
        self.scheduler.start()
        logger.info("память: анализ беседы каждый день в %02d:%02d", MEMORY_ANALYZE_HOUR, MEMORY_ANALYZE_MINUTE)

        pending = await self.store.pending()
        if pending and pending[0].ts < time.time() - DAY:
            logger.info("память: ночной анализ был пропущен, запускаю сейчас")
            self._catch_up = asyncio.create_task(self.run_once())

    async def run_once(self) -> None:
        async with self._lock:
            try:
                bot_info, _ = await get_cached_bot_identity(self.bot)
                self.analyzer.bot_name = bot_info.full_name
                chunks = await self.analyzer.run()
                logger.info("память: анализ закончен, кусков: %s", chunks)
            except Exception as exc:  # noqa: BLE001 — сбой анализа не должен ронять бота
                logger.exception("память: анализ не удался")
                await notify_owner_error(self.bot, exc, context="Анализ беседы для памяти")
            try:
                await self.store.cleanup(int(time.time()))
            except Exception as exc:  # noqa: BLE001
                logger.exception("память: чистка не удалась")
                await notify_owner_error(self.bot, exc, context="Чистка памяти беседы")

    def stop(self) -> None:
        self.scheduler.shutdown(wait=False)


async def start_memory_scheduler(bot: Bot) -> MemoryScheduler | None:
    if not MEMORY_ENABLED:
        logger.info("Память беседы выключена (MEMORY_ENABLED=false)")
        return None
    scheduler = MemoryScheduler(bot, MemoryAnalyzer(memory_store), memory_store)
    try:
        await scheduler.start()
    except Exception as exc:  # noqa: BLE001 — например, база скопирована с чужим владельцем
        logger.exception("память: не запустилась, бот работает без ночного анализа")
        await notify_owner_error(bot, exc, context="Запуск памяти беседы")
        return None
    return scheduler
