"""
Планировщик дней рождения.
Содержит логику для автоматической отправки поздравлений и уведомлений.
"""
import asyncio
import logging
from pathlib import Path
import json
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from aiogram import Bot
from aiogram.enums import ChatAction
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramForbiddenError,
    TelegramBadRequest,
    TelegramRetryAfter,
)

from src.config.settings import (
    TIMEZONE,
    SEND_HOUR,
    SEND_MINUTE,
    CHAT_ID,
    OWNER_CHAT_ID,
    LAST_BIRTHDAY_GREETING_FILE,
    BIRTHDAY_PROBE_DELAY_SEC,
)
from src.bot.handlers.errors import notify_owner_error
from src.bot.services.birthday_service import birthday_service
from src.models.user import DmState
from src.utils.date_utils import today_mmdd

logger = logging.getLogger(__name__)
ACTIVE_USERS_CACHE_FILE = Path("data/cache/active_users_snapshot.json")

def _format_user(user) -> str:
    username = f"@{user.username}" if user.username else None
    return f"{username}({user.user_id})" if username else str(user.user_id)

def _format_user_tuple(user_id: int, username: str | None) -> str:
    username_part = f"@{username}" if username else None
    return f"{username_part}({user_id})" if username_part else str(user_id)

def _load_active_snapshot() -> dict[int, str | None]:
    try:
        if not ACTIVE_USERS_CACHE_FILE.exists():
            return {}
        data = json.loads(ACTIVE_USERS_CACHE_FILE.read_text(encoding="utf-8"))
        return {int(item["user_id"]): item.get("username") for item in data}
    except Exception:
        return {}

def _save_active_snapshot(users: list) -> None:
    try:
        ACTIVE_USERS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = [
            {"user_id": u.user_id, "username": u.username}
            for u in users
            if u.user_id is not None and u.is_active
        ]
        ACTIVE_USERS_CACHE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

class BirthdayScheduler:
    """
    Планировщик для автоматической отправки поздравлений с днями рождения.
    Запускает задачи при старте бота и по расписанию.
    """
    
    def __init__(self, bot: Bot):
        """
        Инициализирует планировщик.
        
        Args:
            bot (Bot): Экземпляр бота для отправки сообщений
        """
        self.bot = bot
        self.scheduler = AsyncIOScheduler(
            timezone=TIMEZONE,
            job_defaults={
                "misfire_grace_time": 300,
                "coalesce": True,
            },
        )
        self.last_greeting_file = Path(LAST_BIRTHDAY_GREETING_FILE)
        self._probe_delay = BIRTHDAY_PROBE_DELAY_SEC
        # Стартовая и ежедневная проверки могут пересечься — без лока поздравят дважды.
        self._greeting_lock = asyncio.Lock()

    def start(self):
        """
        Запускает планировщик и выполняет начальные задачи.
        """
        # При старте: поздравить, если сегодня ДР, и в ЛС прислать только следующего ДР
        loop = asyncio.get_event_loop()
        loop.create_task(self._on_startup_check())
        
        # Настраиваем ежедневное расписание
        self.scheduler.add_job(
            self._daily_check,
            CronTrigger(hour=SEND_HOUR, minute=SEND_MINUTE, timezone=TIMEZONE)
        )
        
        # Запускаем планировщик
        self.scheduler.start()
    
    def _get_last_greeting_date(self) -> str:
        """
        Читает дату последнего поздравления из файла.
        
        Returns:
            str: Дата в формате D.M или пустая строка, если файла нет
        """
        if self.last_greeting_file.exists():
            return self.last_greeting_file.read_text().strip()
        return ""
    
    def _save_greeting_date(self, date_str: str) -> None:
        """
        Сохраняет дату поздравления в файл.
        
        Args:
            date_str (str): Дата в формате D.M
        """
        self.last_greeting_file.parent.mkdir(parents=True, exist_ok=True)
        self.last_greeting_file.write_text(date_str)
    
    async def _send_birthday_greeting(self, todays_birthdays) -> bool:
        """
        Отправляет поздравление для пользователей, взаимодействовавших с ботом.
        Пользователей без взаимодействия игнорирует.
        
        Args:
            todays_birthdays: Список всех именинников
            
        Returns:
            bool: True, если отправлено хотя бы одно поздравление
        """
        async with self._greeting_lock:
            return await self._greet_once_a_day(todays_birthdays)

    async def _greet_once_a_day(self, todays_birthdays) -> bool:
        """Тело _send_birthday_greeting, выполняется под локом."""
        today = today_mmdd(TIMEZONE)
        
        # Проверяем, не поздравляли ли уже сегодня
        if self._get_last_greeting_date() == today:
            return False  # Уже поздравили сегодня
        
        # Генерируем поздравления (только для взаимодействовавших)
        greetings, not_interacted, failed = await birthday_service.generate_birthday_messages(todays_birthdays)

        sent = False
        for user, greeting in greetings:
            try:
                await self._throttled_call(lambda: self.bot.send_message(
                    CHAT_ID,
                    greeting,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                ))
            except TelegramAPIError as exc:
                failed.append((user, exc))
                continue
            if not sent:
                # Сразу после первой отправки: рестарт посреди списка не должен поздравить повторно.
                self._save_greeting_date(today)
                sent = True

        for user, exc in failed:
            logger.warning("Не удалось поздравить %s: %s", _format_user(user), exc)
            await notify_owner_error(
                self.bot, exc, tg_id=user.user_id, username=user.username,
                context="Поздравление с ДР не отправлено", extra=user.name)

        if sent:
            return True

        if not_interacted:
            logger.info(
                "Пропущены поздравления. Не активировали бота: %s",
                len(not_interacted),
            )
        return False
    
    async def _notify_next_birthday(self):
        """
        Отправляет уведомление о ближайшем дне рождения владельцу бота в ЛС.
        Выполняется один раз при запуске.
        """
        notification = birthday_service.get_next_birthday_notification(TIMEZONE)
        if not notification:
            return
        try:
            await self.bot.send_message(
                OWNER_CHAT_ID,
                notification,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось отправить уведомление о ближайшем ДР владельцу: %s", exc)
    
    async def _on_startup_check(self):
        """
        При запуске: отправить поздравления, если сегодня есть ДР и еще не поздравляли,
        и уведомить владельца о следующем ДР.
        """
        await self._refresh_usernames()
        await self._refresh_access_flags()
        todays_birthdays = birthday_service.get_todays_birthdays(TIMEZONE)
        if todays_birthdays:
            await self._send_birthday_greeting(todays_birthdays)
        
        # При запуске всегда отправляем информацию о следующем ДР
        await self._notify_next_birthday()

    async def _throttled_call(self, make_call):
        """Один Telegram-вызов с паузой и одним ретраем на TelegramRetryAfter.

        make_call: callable без аргументов, возвращающий свежую корутину
        (чтобы вызов можно было повторить). Результат возвращается; любые
        исключения, кроме обработанного RetryAfter, пробрасываются наружу
        для классификации вызывающим.
        """
        await asyncio.sleep(self._probe_delay)
        try:
            return await make_call()
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 0.5)
            return await make_call()

    async def _refresh_usernames(self) -> None:
        """Обновляет usernames при старте бота, где доступно по user_id."""
        updated_users: list[str] = []
        checked = 0
        unreachable = 0
        for user in birthday_service.users:
            if user.user_id is None:
                continue
            checked += 1
            try:
                chat = await self._throttled_call(
                    lambda uid=user.user_id: self.bot.get_chat(uid)
                )
            except Exception as exc:  # noqa: BLE001
                # get_chat недоступен для тех, у кого нет диалога с ботом (ЛС не открыта).
                unreachable += 1
                continue
            username = getattr(chat, "username", None)
            if username and username != user.username:
                before = user.username or "null"
                after = username
                user.username = username
                updated_users.append(f"{before} -> {after}")
        if updated_users:
            birthday_service.save_users()
        filled = sum(1 for user in birthday_service.users if user.username)
        total = len(birthday_service.users)  # учитываем всех, даже без user_id
        details = f" ({' | '.join(updated_users)})" if updated_users else ""
        logger.info(
            "Обновлены логины: %s/%s/%s%s; недостижимо: %s",
            len(updated_users),
            filled,
            total,
            details,
            unreachable,
        )

    async def _refresh_access_flags(self) -> None:
        """Обновляет dm_state по факту доступности пользователя для бота."""
        import ssl
        from aiohttp import ClientOSError
        changed = False
        total_users = 0
        snapshot_before = _load_active_snapshot()
        n_blocked = n_never = n_deactivated = n_network = n_other = 0
        deactivated_now = []
        for user in birthday_service.users:
            if user.user_id is None:
                continue
            total_users += 1
            old_state = user.dm_state
            was_active = user.is_active
            try:
                await self._throttled_call(
                    lambda uid=user.user_id: self.bot.send_chat_action(uid, action=ChatAction.TYPING)
                )
            except TelegramForbiddenError as exc:
                msg = (exc.message or "").lower()
                if "blocked" in msg:
                    user.dm_state = DmState.BLOCKED
                    n_blocked += 1
                elif "deactivated" in msg or "deleted" in msg:
                    user.dm_state = DmState.DEACTIVATED
                    n_deactivated += 1
                elif "initiate" in msg:
                    user.dm_state = DmState.NEVER_STARTED
                    n_never += 1
                else:
                    n_other += 1
                    logger.debug("Неклассифицированный 403 для %s: %s", user.user_id, exc.message)
            except TelegramBadRequest as exc:
                msg = (exc.message or "").lower()
                if "chat not found" in msg or "initiate" in msg:
                    # У бота нет диалога с пользователем — ЛС не открыта.
                    user.dm_state = DmState.NEVER_STARTED
                    n_never += 1
                elif "deactivated" in msg or "deleted" in msg:
                    user.dm_state = DmState.DEACTIVATED
                    n_deactivated += 1
                else:
                    n_other += 1
                    logger.debug("Неклассифицированный BadRequest для %s: %s", user.user_id, exc.message)
            except (ClientOSError, ssl.SSLError):
                n_network += 1
            except Exception as exc:  # noqa: BLE001
                n_other += 1
                logger.debug("Прочая ошибка пинга %s: %r", user.user_id, exc)
            else:
                user.dm_state = DmState.REACHABLE
            if user.dm_state != old_state:
                changed = True
            if was_active and not user.is_active:
                deactivated_now.append(user)
        if changed:
            birthday_service.save_users()

        active_users_now = [u for u in birthday_service.users if u.user_id is not None and u.is_active]
        active_count = len(active_users_now)

        activated = [u for u in active_users_now if u.user_id not in snapshot_before]
        deactivated_for_delta = []
        for uid, uname in snapshot_before.items():
            if all(u.user_id != uid for u in active_users_now):
                deactivated_for_delta.append((uid, uname))

        delta_parts: list[str] = []
        if activated:
            delta_parts.append(" | ".join("+" + _format_user(u) for u in activated))
        if deactivated_now or deactivated_for_delta:
            combined: list[str] = []
            seen: set[int] = set()
            for uid, uname in deactivated_for_delta:
                if uid in seen:
                    continue
                seen.add(uid)
                combined.append("-" + _format_user_tuple(uid, uname))
            for u in deactivated_now:
                if u.user_id in seen:
                    continue
                seen.add(u.user_id)
                combined.append("-" + _format_user(u))
            if combined:
                delta_parts.append(" | ".join(combined))

        changes = f" ({' | '.join(delta_parts)})" if delta_parts else ""
        logger.info(
            "Подписаны на поздравления: %s/%s%s; забанили: %s; не начали диалог: %s; "
            "удалён: %s; сетевых: %s; прочих: %s",
            active_count,
            total_users,
            changes,
            n_blocked,
            n_never,
            n_deactivated,
            n_network,
            n_other,
        )

        _save_active_snapshot(active_users_now)

    async def _daily_check(self):
        """
        Ежедневная проверка: если сегодня есть ДР — поздравить в беседе.
        После проверки отправляем владельцу уведомление о следующем ДР независимо от того,
        было ли поздравление (чтобы помнить о ближайшей дате даже без активации пользователей).
        """
        await self._refresh_usernames()
        await self._refresh_access_flags()
        todays_birthdays = birthday_service.get_todays_birthdays(TIMEZONE)
        if todays_birthdays:
            await self._send_birthday_greeting(todays_birthdays)
            # Сообщаем владельцу о следующем ДР даже если поздравление не отправилось
            await self._notify_next_birthday()
    
    def stop(self):
        """
        Останавливает планировщик.
        """
        self.scheduler.shutdown()

def start_birthday_scheduler(bot: Bot):
    """Запускает планировщик дней рождения."""
    scheduler = BirthdayScheduler(bot)
    scheduler.start()
    return scheduler
