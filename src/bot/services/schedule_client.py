"""HTTP-клиент к JSON-API расписания."""
import logging
from datetime import date

import aiohttp

logger = logging.getLogger(__name__)

# UA обычного браузера: дефолтный `Python/aiohttp` в чужих логах читается как парсер,
# а запросов у нас единицы в сутки к тому же публичному эндпоинту, который дёргает их
# собственный фронтенд. Меняется аргументом конструктора.
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/26.5 Safari/605.1.15"
)


class ScheduleError(Exception):
    """Ошибка обращения к API расписания (сеть, 5xx, невалидный JSON)."""


class ScheduleClient:
    def __init__(self, base_url: str, faculty_id: int, timeout: int,
                 user_agent: str = DEFAULT_USER_AGENT):
        self.base_url = base_url.rstrip("/")
        self.faculty_id = faculty_id
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.headers = {
            "User-Agent": user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "ru-RU,ru;q=0.9",
        }

    async def fetch_week(self, group_id: int, monday: date) -> list[dict]:
        """Возвращает плоский список lessons за неделю с подмешанным __date."""
        url = f"{self.base_url}/api/v1/ruz/scheduler/{group_id}?date={monday:%Y-%m-%d}"

        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                async with aiohttp.ClientSession(timeout=self.timeout) as session:
                    async with session.get(url, headers=self.headers) as resp:
                        if resp.status >= 500:
                            raise ScheduleError(f"HTTP {resp.status} от API расписания")
                        if resp.status != 200:
                            raise ScheduleError(f"HTTP {resp.status} от API расписания (без retry)")
                        data = await resp.json()
                        # О своём сбое портал сообщает с кодом 200; без проверки он выглядит как неделя без пар.
                        if data.get("error"):
                            raise ScheduleError(f"портал: {data.get('text') or 'ошибка без описания'}")
                        return self._flatten(data)
            except ScheduleError as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning("API расписания %s упал (попытка %s): %s, повторяю", url, attempt + 1, exc)
                    continue
                raise
            except (aiohttp.ClientError, TimeoutError) as exc:
                last_exc = ScheduleError(f"сеть: {exc}")
                if attempt == 0:
                    logger.warning("API расписания %s сеть (попытка %s): %s, повторяю", url, attempt + 1, exc)
                    continue
                raise last_exc
        raise last_exc or ScheduleError("неизвестная ошибка")

    @staticmethod
    def _flatten(data: dict) -> list[dict]:
        out: list[dict] = []
        for day in data.get("days", []):
            day_date = day.get("date")
            for lesson in day.get("lessons", []):
                lesson_with_date = dict(lesson)
                lesson_with_date["__date"] = day_date
                out.append(lesson_with_date)
        return out

    def public_url(self, group_id: int, monday: date) -> str:
        """Frontend URL для гиперссылки в сообщениях об ошибке."""
        # Без zero-padding в дате, как в реальной ссылке frontend'а
        d = f"{monday.year}-{monday.month}-{monday.day}"
        return f"{self.base_url}/faculty/{self.faculty_id}/groups/{group_id}?date={d}"
