"""
Сервис для работы с днями рождения.
Содержит логику для поиска именинников и генерации поздравлений.
"""
import asyncio
import logging
from typing import List, Optional
from zoneinfo import ZoneInfo

from src.models.user import DmState, User
from src.utils.date_utils import (
    today_mmdd,
    get_next_birthday,
    parse_day_month,
    format_next_birthday_date,
)
from src.utils.render_utils import render_html_with_code
from src.utils.text_utils import load_birthdays, build_mention_list, save_birthdays
from src.bot.services.llm_service import LLMServiceError, send_birthday_request
from src.config.settings import (
    PROMPT_TEMPLATE_BIRTHDAY_ACTIVE,
    PROMPT_TEMPLATE_BIRTHDAY_FORMER,
)
from src.core.emoji import E

logger = logging.getLogger(__name__)

# Паузы перед повторными попытками генерации; всего попыток на одну больше.
GREETING_RETRY_DELAYS_SEC = (5, 30)

class BirthdayService:
    """
    Сервис для работы с днями рождения пользователей.
    Загружает данные, находит именинников и генерирует поздравления.
    """
    
    def __init__(self):
        self.users = load_birthdays()
    
    def get_todays_birthdays(self, timezone: ZoneInfo) -> List[User]:
        """
        Получает список пользователей, у которых сегодня день рождения.
        
        Args:
            timezone (ZoneInfo): Часовой пояс для определения текущей даты
            
        Returns:
            List[User]: Список именинников
        """
        now_str = today_mmdd(timezone)
        today_day, today_month = parse_day_month(now_str)

        todays_users: List[User] = []
        for user in self.users:
            try:
                day, month = parse_day_month(user.birthday)
                if day == today_day and month == today_month:
                    todays_users.append(user)
            except ValueError:
                continue
        return todays_users

    def get_next_birthday_user(self, timezone: ZoneInfo) -> Optional[User]:
        """
        Получает пользователя с ближайшим днем рождения.
        
        Args:
            timezone (ZoneInfo): Часовой пояс
            
        Returns:
            Optional[User]: Пользователь с ближайшим днем рождения или None
        """
        today = today_mmdd(timezone)
        return get_next_birthday(self.users, today)
    
    def _split_by_status(self, users: List[User]):
        active = [u for u in users if u.status != "-"]
        former = [u for u in users if u.status == "-"]
        return active, former

    def _get_users_with_same_birthday(self, birthday: str) -> List[User]:
        """Возвращает всех пользователей с указанной датой рождения."""
        same_birthday_users: List[User] = []
        try:
            target_day, target_month = parse_day_month(birthday)
        except ValueError:
            return []

        for user in self.users:
            try:
                day, month = parse_day_month(user.birthday)
                if day == target_day and month == target_month:
                    same_birthday_users.append(user)
            except ValueError:
                continue
        return same_birthday_users

    async def generate_birthday_messages(
        self, users: List[User]
    ) -> tuple[List[tuple[User, str]], List[User], List[tuple[User, Exception]]]:
        """
        Генерирует поздравления для всех, кто от них не отказался (User.is_active).
        Создаёт отдельное поздравление для каждого активного/отчисленного пользователя.
        Сбой по одному имениннику не отменяет поздравления остальных.
        
        Returns:
            (поздравления, отказавшиеся, сбои генерации)
        """
        recipients = [u for u in users if u.is_active]
        opted_out = [u for u in users if not u.is_active]
        active, former = self._split_by_status(recipients)

        greetings: List[tuple[User, str]] = []
        failed: List[tuple[User, Exception]] = []
        for group, template in (
            (active, PROMPT_TEMPLATE_BIRTHDAY_ACTIVE),
            (former, PROMPT_TEMPLATE_BIRTHDAY_FORMER or PROMPT_TEMPLATE_BIRTHDAY_ACTIVE),
        ):
            if not template:
                continue
            for user in group:
                try:
                    text = await self._request_greeting(template.format(mentions=user.name))
                except Exception as exc:  # noqa: BLE001
                    failed.append((user, exc))
                    continue
                # Экранируем до подстановки упоминаний: «<3» от модели ломает parse_mode=HTML.
                greetings.append((user, self._enrich_mentions(render_html_with_code(text), [user])))

        return greetings, opted_out, failed

    @staticmethod
    async def _request_greeting(prompt: str) -> str:
        """Запрос к LLM с повторами: день рождения раз в году, разовый сбой API не повод его пропустить."""
        for delay in GREETING_RETRY_DELAYS_SEC:
            try:
                return await send_birthday_request(prompt)
            except LLMServiceError as exc:
                logger.warning("Поздравление не сгенерировано, повтор через %s с: %s", delay, exc)
                await asyncio.sleep(delay)
        return await send_birthday_request(prompt)

    @staticmethod
    def _enrich_mentions(text: str, users: List[User]) -> str:
        """Заменяет @id<user_id>, @Имя или Имя на кликабельную ссылку."""
        result = text
        for user in users:
            if user.user_id is None:
                continue
            anchor = user.mention_html()
            at_name = f"@{user.name}"
            at_id = f"@id{user.user_id}"

            if anchor in result:
                continue
            if at_id in result:
                result = result.replace(at_id, anchor, 1)
                result = result.replace(f"{anchor} {user.name}", anchor)
                continue
            if at_name in result:
                result = result.replace(at_name, anchor)
                continue
            if user.name in result:
                result = result.replace(user.name, anchor, 1)
        return result
    
    def get_next_birthday_notification(self, timezone: ZoneInfo) -> Optional[str]:
        """
        Создает уведомление о следующем дне рождения для ЛС владельца.
        Формат: "Следующий день рождения:\nИван Иванович, Петр Петрович и Сергей Сергеевич — 20 января"
        
        Args:
            timezone (ZoneInfo): Часовой пояс
            
        Returns:
            Optional[str]: Текст уведомления или None, если нет данных
        """
        next_user = self.get_next_birthday_user(timezone)
        if not next_user:
            return None
        
        # Находим ВСЕХ пользователей с этим днем рождения
        same_birthday_users = self._get_users_with_same_birthday(next_user.birthday)

        # Если список пустой, используем next_user
        users_to_mention = same_birthday_users if same_birthday_users else [next_user]

        # Получаем дату СЛЕДУЮЩЕГО дня рождения
        formatted_date = format_next_birthday_date(next_user.birthday, timezone)

        # Создаем список упоминаний всех людей в этот день
        mentions = build_mention_list(users_to_mention)

        notification = (
            f"{E.PARTY} "
            f"Следующий день рождения:\n{mentions} — {formatted_date}"
        )
        return notification
    
    def find_user(self, user_id: int) -> Optional[User]:
        """Запись по Telegram user_id или None."""
        return next((u for u in self.users if u.user_id == user_id), None)

    def mark_reachable(self, user_id: int) -> None:
        """Человек написал боту в ЛС — значит, доступен. Согласие на поздравления не трогаем."""
        user = self.find_user(user_id)
        if user and user.dm_state != DmState.REACHABLE:
            user.dm_state = DmState.REACHABLE
            self.save_users()

    def set_subscribed(self, user: User, subscribed: bool) -> bool:
        """Меняет согласие на поздравления. False — оно и так было таким."""
        if user.subscribed == subscribed:
            return False
        user.subscribed = subscribed
        self.save_users()
        return True

    def link_user_id(self, user_id: int, username: Optional[str]) -> Optional[User]:
        """
        Проставляет user_id записи, у которой известен только ник.
        Bot API не отдаёт id по нику, поэтому ждём, пока человек сам напишет.
        
        Returns:
            Optional[User]: Обновлённая запись или None, если связывать нечего
        """
        if not username or self.find_user(user_id):
            return None
        for user in self.users:
            if user.user_id is None and user.username and user.username.lower() == username.lower():
                user.user_id = user_id
                self.save_users()
                logger.info("ДР: для @%s подхвачен user_id=%s", username, user_id)
                return user
        return None

    def reload_users(self) -> None:
        """
        Перезагружает список пользователей из файла.
        Полезно, если данные были изменены во время работы бота.
        """
        self.users = load_birthdays()

    def save_users(self) -> None:
        """Сохраняет текущий список пользователей в файл."""
        save_birthdays(self.users)

# Создаем глобальный экземпляр сервиса дней рождения
birthday_service = BirthdayService()
