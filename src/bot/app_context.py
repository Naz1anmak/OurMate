"""Зависимости, собранные при старте. Диспетчер передаёт их хендлерам аргументом `app`."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.bot.scheduler.pinned_schedule_scheduler import PinnedScheduleScheduler
    from src.bot.scheduler.reminder_scheduler import ReminderScheduler
    from src.bot.tools.registry import ToolRegistry
    from src.bot.services.interject.service import Interjector
    from src.bot.services.schedule_refresher import ScheduleRefresher


@dataclass(frozen=True)
class AppContext:
    tool_registry: ToolRegistry
    reminder_scheduler: ReminderScheduler
    pinned_scheduler: PinnedScheduleScheduler
    # None — автообновление расписания выключено в настройках.
    schedule_refresher: ScheduleRefresher | None = None
    # None — влезание в разговор выключено.
    interjector: Interjector | None = None
