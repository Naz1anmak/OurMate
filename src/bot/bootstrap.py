"""Сборка приложения: хранилища, планировщики и реестр тулов."""
from __future__ import annotations

import logging

from aiogram import Bot

from src.bot.app_context import AppContext
from src.bot.scheduler.birthday_scheduler import start_birthday_scheduler
from src.bot.scheduler.memory_scheduler import start_memory_scheduler
from src.bot.scheduler.pinned_schedule_scheduler import PinnedScheduleScheduler
from src.bot.scheduler.reminder_scheduler import ReminderScheduler
from src.bot.scheduler.schedule_auto_refresh_scheduler import start_schedule_auto_refresh_scheduler
from src.bot.scheduler.schedule_scheduler import start_schedule_scheduler
from src.bot.tools.registry import ToolRegistry
from src.bot.services.interject.service import build_interjector
from src.bot.services.notes_store import notes_store
from src.bot.tools.memory_tools import build_memory_registry
from src.bot.tools.notes_tools import build_notes_registry
from src.bot.services.ping_store import ping_store
from src.bot.tools.reminder_tools import build_reminder_registry
from src.bot.services.schedule_client import ScheduleClient
from src.bot.services.schedule_refresher import ScheduleRefresher
from src.bot.services.schedule_service import schedule_service
from src.bot.tools.schedule_tools import build_schedule_registry
from src.bot.services.usage_limit_store import usage_limit_store
from src.bot.tools.web_search_tool import build_web_search_registry
from src.config.settings import (
    SCHEDULE_API_BASE_URL, SCHEDULE_API_FACULTY_ID, SCHEDULE_API_HTTP_TIMEOUT,
    SCHEDULE_API_WEEKS_AHEAD, SCHEDULE_API_LAZY_TTL_MIN, SCHEDULE_API_GROUP_IDS,
    SCHEDULE_AUTO_UPDATE_ENABLED, TAVILY_API_KEY,
)

logger = logging.getLogger(__name__)


async def build_app_context(bot: Bot) -> AppContext:
    """Готовит хранилища, запускает планировщики и собирает зависимости хендлеров."""
    refresher = _build_schedule_refresher()

    start_birthday_scheduler(bot)
    start_schedule_scheduler(bot, refresher)
    pinned_scheduler = PinnedScheduleScheduler(bot, refresher)
    start_schedule_auto_refresh_scheduler(bot, refresher, pinned_scheduler)
    reminder_scheduler = ReminderScheduler(bot)
    await reminder_scheduler.start()

    await _init_stores()
    await start_memory_scheduler(bot)

    pinned_scheduler.start()
    tool_registry = _build_tool_registry(refresher, reminder_scheduler)
    logger.info("Планировщики запущены")

    return AppContext(
        tool_registry=tool_registry,
        reminder_scheduler=reminder_scheduler,
        pinned_scheduler=pinned_scheduler,
        schedule_refresher=refresher,
        interjector=build_interjector(bot, tool_registry),
    )


async def _init_stores() -> None:
    await usage_limit_store.init()
    removed = await usage_limit_store.cleanup_old()
    logger.info("usage-лимиты: стор готов, подметено старых строк: %s", removed)

    await ping_store.init()
    logger.info("пинг-лист: стор готов")

    await notes_store.init()
    removed_notes = await notes_store.cleanup_old()
    logger.info("списки: стор готов, подметено старых: %s", removed_notes)


def _build_schedule_refresher() -> ScheduleRefresher | None:
    if not SCHEDULE_AUTO_UPDATE_ENABLED:
        logger.info("Автообновление расписания выключено (SCHEDULE_AUTO_UPDATE_ENABLED=false)")
        return None
    client = ScheduleClient(
        base_url=SCHEDULE_API_BASE_URL,
        faculty_id=SCHEDULE_API_FACULTY_ID,
        timeout=SCHEDULE_API_HTTP_TIMEOUT,
    )
    logger.info("Автообновление расписания включено, группы: %s", list(SCHEDULE_API_GROUP_IDS))
    return ScheduleRefresher(
        client=client,
        schedule_service=schedule_service,
        group_ids=SCHEDULE_API_GROUP_IDS,
        weeks_ahead=SCHEDULE_API_WEEKS_AHEAD,
        lazy_ttl_min=SCHEDULE_API_LAZY_TTL_MIN,
    )


def _build_tool_registry(refresher: ScheduleRefresher | None,
                         reminder_scheduler: ReminderScheduler) -> ToolRegistry:
    """Общий реестр тулов для вопросов обычным текстом. Расписание работает и без refresher."""
    registry = build_schedule_registry(refresher=refresher)
    if TAVILY_API_KEY:
        registry.merge(build_web_search_registry())
    else:
        logger.info("web_search выключен (TAVILY_API_KEY не задан)")
    registry.merge(build_reminder_registry(scheduler=reminder_scheduler))
    registry.merge(build_notes_registry())
    registry.merge(build_memory_registry())
    logger.info("Реестр тулов собран (refresh: %s): %s",
                "вкл" if refresher else "выкл", ", ".join(name for name, _ in registry.items()))
    return registry
