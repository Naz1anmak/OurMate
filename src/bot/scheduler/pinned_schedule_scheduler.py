"""
Планировщик обновления закреплённого сообщения с расписанием.
"""
import asyncio
import logging
from datetime import date
from html import escape
from pathlib import Path
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramBadRequest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from src.config.settings import (
    CHAT_ID,
    OWNER_CHAT_ID,
    TIMEZONE,
    PINNED_SCHEDULE_ENABLED,
    PINNED_SCHEDULE_UPDATE_HOUR,
    PINNED_SCHEDULE_UPDATE_MINUTE,
    PINNED_SCHEDULE_MESSAGE_FILE,
    PINNED_SCHEDULE_DAYS_AHEAD,
    SCHEDULE_AUTO_REFRESH_HOURS,
    SCHEDULE_AUTO_UPDATE_ENABLED,
)
from src.bot.services.schedule_service import schedule_service, ScheduleEvent
from src.core.emoji import E

logger = logging.getLogger(__name__)

# Telegram периодически отдаёт ложные "message to edit not found" / "message can't be
# edited" на реально живое сообщение — особенно на свежей сессии сразу после старта
# (первые API-вызовы по холодному соединению). Поэтому не пересоздаём закреп по первой
# же ошибке: ретраим правку, и только если она не прошла за все попытки — шлём заново.
# Иначе транзиент рушит валидный закреп и плодит дубли.
_EDIT_RETRY_ATTEMPTS = 3
_EDIT_RETRY_DELAY = 2.0

# Пометка в файле с id: сообщение не только отправлено, но и закреплено.
_PINNED_MARK = "pinned"


class PinnedScheduleScheduler:
    def __init__(self, bot: Bot, refresher=None):
        self.bot = bot
        self.refresher = refresher  # None — автообновление выключено
        self._pin_failure_reported = False
        self.scheduler = AsyncIOScheduler(
            timezone=TIMEZONE,
            job_defaults={
                "misfire_grace_time": 300,
                "coalesce": True,
            },
        )

    def start(self):
        if not PINNED_SCHEDULE_ENABLED:
            logger.info("Закреп расписания: отключено в конфиге")
            return

        # Портал проверяется днём отдельно; здесь остаётся перерисовать «сегодня» и «завтра».
        checked_by_day = SCHEDULE_AUTO_UPDATE_ENABLED and SCHEDULE_AUTO_REFRESH_HOURS
        self.scheduler.add_job(
            self.update_now if checked_by_day else self._cron_job,
            CronTrigger(
                hour=PINNED_SCHEDULE_UPDATE_HOUR,
                minute=PINNED_SCHEDULE_UPDATE_MINUTE,
                timezone=TIMEZONE,
            ),
        )
        self.scheduler.start()
        asyncio.create_task(self._cron_job())  # сразу первый прогон
        logger.info("Закреп расписания: задача запланирована, сразу обновляем")

    async def _cron_job(self):
        if self.refresher is not None:
            try:
                result = await self.refresher.force_refresh("cron:pinned")
                if result.diff_message:
                    await self.bot.send_message(
                        CHAT_ID, result.diff_message,
                        parse_mode="HTML", disable_web_page_preview=True,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("cron:pinned refresh упал: %s", exc)
        await self._update_pinned_message()

    async def update_now(self):
        """Публичная обёртка: рендер закрепа БЕЗ refresh."""
        await self._update_pinned_message()

    async def _update_pinned_message(self):
        text = _build_pinned_text()

        pinned_id = _load_pinned_id(PINNED_SCHEDULE_MESSAGE_FILE)

        if text is None and schedule_service.known_groups == frozenset({""}):
            logger.info("Закреп расписания: расписание ещё не скачано, закреп не трогаем")
            return

        if text is None:
            # Нет будущих пар — удаляем сообщение, если было
            if pinned_id is not None:
                deleted = False
                try:
                    await self.bot.delete_message(CHAT_ID, pinned_id)
                    logger.info("Закреп расписания удалён (нет будущих пар, id=%s)", pinned_id)
                    deleted = True
                except Exception as exc:
                    logger.warning("Не удалось удалить закреп расписания id=%s: %s", pinned_id, exc)
                if not deleted:
                    # Сообщение старше 48 ч — удалить нельзя, но открепить можно
                    try:
                        await self.bot.unpin_chat_message(CHAT_ID, message_id=pinned_id)
                        logger.info("Закреп расписания откреплён (нет будущих пар, id=%s)", pinned_id)
                    except Exception as exc:
                        logger.warning("Не удалось открепить закреп расписания id=%s: %s", pinned_id, exc)
                _clear_pinned_id(PINNED_SCHEDULE_MESSAGE_FILE)
            return

        if pinned_id is None:
            await self._send_and_pin(text)
            return

        if await self._try_edit_pinned(text, pinned_id):
            if not _is_pinned(PINNED_SCHEDULE_MESSAGE_FILE):
                # В прошлый раз закрепить не вышло. Без звука: обновление идёт и в полночь.
                await self._pin(pinned_id, disable_notification=True)
            return
        # Все попытки правки исчерпаны (либо нет прав) — пересоздаём закреп.
        await self._send_and_pin(text)

    async def _try_edit_pinned(self, text: str, pinned_id: int) -> bool:
        """Правит закреп с ретраями. True — успех (или текст не изменился);
        False — все попытки исчерпаны / нет прав, нужно пересоздавать."""
        for attempt in range(1, _EDIT_RETRY_ATTEMPTS + 1):
            try:
                await self.bot.edit_message_text(
                    text,
                    chat_id=CHAT_ID,
                    message_id=pinned_id,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                logger.info("Закреп расписания обновлён (id=%s)", pinned_id)
                return True
            except TelegramForbiddenError as exc:
                # Нет прав на правку — ретраи не помогут, сразу пересоздаём.
                logger.warning("Нет прав на редактирование закрепа id=%s: %s; отправляем заново", pinned_id, exc)
                return False
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc):
                    logger.info("Закреп расписания: текст не изменился, пропускаем (id=%s)", pinned_id)
                    return True
                if attempt < _EDIT_RETRY_ATTEMPTS:
                    logger.warning(
                        "Правка закрепа id=%s не удалась (попытка %d/%d): %s; ретрай через %.0f c",
                        pinned_id, attempt, _EDIT_RETRY_ATTEMPTS, exc, _EDIT_RETRY_DELAY,
                    )
                    await asyncio.sleep(_EDIT_RETRY_DELAY)
                    continue
                logger.warning(
                    "Правка закрепа id=%s не удалась за %d попыток: %s; отправляем заново",
                    pinned_id, _EDIT_RETRY_ATTEMPTS, exc,
                )
                return False
            except Exception as exc:  # noqa: BLE001
                if attempt < _EDIT_RETRY_ATTEMPTS:
                    logger.warning(
                        "Правка закрепа id=%s упала (попытка %d/%d): %s; ретрай через %.0f c",
                        pinned_id, attempt, _EDIT_RETRY_ATTEMPTS, exc, _EDIT_RETRY_DELAY,
                    )
                    await asyncio.sleep(_EDIT_RETRY_DELAY)
                    continue
                logger.warning(
                    "Правка закрепа id=%s упала за %d попыток: %s; отправляем заново",
                    pinned_id, _EDIT_RETRY_ATTEMPTS, exc,
                )
                return False
        return False

    async def _send_and_pin(self, text: str):
        try:
            msg = await self.bot.send_message(
                CHAT_ID,
                text,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            _save_pinned_id(PINNED_SCHEDULE_MESSAGE_FILE, msg.message_id)
            logger.info("Расписание для закрепа отправлено (id=%s)", msg.message_id)
            await self._pin(msg.message_id)
        except Exception as exc:
            logger.warning("Не удалось отправить закреп с расписанием: %s", exc)

    async def _pin(self, message_id: int, *, disable_notification: bool = False) -> None:
        """Закрепляет сообщение. Не вышло — говорит владельцу и пробует при следующем обновлении."""
        try:
            await self.bot.pin_chat_message(CHAT_ID, message_id, disable_notification=disable_notification)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось закрепить расписание (id=%s): %s", message_id, exc)
            await self._report_pin_failure(exc)
            return
        _save_pinned_id(PINNED_SCHEDULE_MESSAGE_FILE, message_id, pinned=True)
        self._pin_failure_reported = False
        logger.info("Расписание закреплено (id=%s)", message_id)

    async def _report_pin_failure(self, exc: Exception) -> None:
        if self._pin_failure_reported:
            return
        if "not enough rights" in str(exc):
            reason = "нет права «Закрепление сообщений». Включите его боту в настройках администраторов беседы"
        else:
            reason = escape(str(exc))
        try:
            await self.bot.send_message(
                OWNER_CHAT_ID,
                f"{E.WARNING} Не смог закрепить расписание в беседе: {reason}.\n"
                "При следующем обновлении попробую ещё раз.",
                parse_mode="HTML",
            )
            self._pin_failure_reported = True
        except Exception as send_exc:  # noqa: BLE001
            logger.warning("Не удалось сообщить владельцу о закрепе: %s", send_exc)

    def stop(self):
        self.scheduler.shutdown()

def _build_pinned_text() -> Optional[str]:
    """Формирует текст закреплённого сообщения. None => удалить закреп."""
    effective_date, day_label, base_title_today = schedule_service.get_effective_date_with_titles(TIMEZONE)
    today_events = schedule_service.get_classes_for_date(effective_date)
    lines: list[str] = []
    used_next_date: Optional[date] = None

    # Блок «Сегодня/Завтра»
    if today_events:
        lines.append(schedule_service.format_day_block(effective_date, base_title_today, icon_common=str(E.NO_CLASS_BOOKS)))
    else:
        base_empty = schedule_service.get_no_pairs_message(day_label)
        next_date, next_events = schedule_service.get_next_classes_after(effective_date)
        if next_date and next_events:
            next_block = schedule_service.format_next_classes_block(next_date)
            used_next_date = next_date
            lines.append(f"{base_empty}\n\n{next_block}")
        else:
            return None

    # Следующие учебные дни, ограниченные PINNED_SCHEDULE_DAYS_AHEAD
    grouped = _group_events_from(effective_date, limit=PINNED_SCHEDULE_DAYS_AHEAD)
    for idx, (day, _events) in enumerate(grouped):
        if idx == 0 and today_events:
            continue  # уже вывели блок сегодня
        if used_next_date and day == used_next_date:
            continue  # уже показали в блоке «Следующие пары»
        lines.append("")
        lines.append(_format_day_block(day))

    return "\n".join([line for line in lines if line is not None])

def _group_events_from(start_date: date, *, limit: int) -> list[tuple[date, list[ScheduleEvent]]]:
    """Первые `limit` уникальных дат с событиями, начиная с start_date."""
    seen: list[date] = []
    for ev in schedule_service.events:
        d = ev.start.date()
        if d < start_date:
            continue
        if d not in seen:
            seen.append(d)
            if len(seen) >= limit:
                break
    return [(d, [e for e in schedule_service.events if e.start.date() == d]) for d in seen]

def _format_day_block(day: date) -> str:
    """Заголовок «Во вторник (DD.MM)» + блок(и) пар через сервис."""
    day_title = schedule_service.weekday_with_preposition(day).capitalize()
    base_title = f"{day_title} ({day.strftime('%d.%m')})"
    return schedule_service.format_day_block(day, base_title)

def _load_pinned_id(path: Path) -> Optional[int]:
    try:
        if not path.exists():
            return None
        raw = path.read_text(encoding="utf-8").strip()
        return int(raw.split()[0]) if raw else None
    except Exception:
        return None

def _is_pinned(path: Path) -> bool:
    try:
        return path.read_text(encoding="utf-8").split()[1:] == [_PINNED_MARK]
    except Exception:
        return False

def _save_pinned_id(path: Path, message_id: int, *, pinned: bool = False) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{message_id} {_PINNED_MARK}" if pinned else str(message_id), encoding="utf-8")
    except Exception:
        pass

def _clear_pinned_id(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except Exception:
        pass
