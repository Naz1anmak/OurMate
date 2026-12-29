"""
Модуль конфигурации приложения.
Содержит все настройки, загружаемые из переменных окружения.
"""
from dotenv import load_dotenv
import os
from pathlib import Path
from zoneinfo import ZoneInfo

def _get_env(name: str, default=None, cast=None, log_default: bool = False):
    """Возвращает значение переменной окружения с опциональным кастом и логом по умолчанию."""
    val = os.getenv(name)
    if val is None:
        if log_default:
            print(f"[CONFIG] {name} не задан, используем значение по умолчанию: {default}")
        val = default
    if cast and val is not None:
        return cast(val)
    return val

def _require_env(name: str, cast=str):
    """Обязательная переменная: без неё бот не запустится — называем её вместо стектрейса."""
    val = (os.getenv(name) or "").strip()
    if not val:
        raise SystemExit(f"[CONFIG] Не задана обязательная переменная {name} (см. .env.example)")
    try:
        return cast(val)
    except ValueError:
        raise SystemExit(f"[CONFIG] Неверное значение {name}: ожидается число") from None

# Загружаем переменные окружения из файла .env
load_dotenv()

# Режим окружения
ENV = _get_env("ENV", "dev", log_default=True)

# ===== TELEGRAM НАСТРОЙКИ =====
# Токен бота из BotFather
TOKEN = _require_env("BOT_TOKEN")

# ID чата владельца для личных уведомлений
OWNER_CHAT_ID = _require_env("OWNER_CHAT_ID", cast=int)

# ID группы для отправки поздравлений
CHAT_ID = _require_env("CHAT_ID", cast=int)

# Опциональный прокси для Telegram Bot API (пример: login:password@host:port или host:port)
TELEGRAM_PROXY_URL = _get_env("TELEGRAM_PROXY_URL", "", log_default=False).strip()
TELEGRAM_PROXY_ENABLED = _get_env("TELEGRAM_PROXY_ENABLED", "false", log_default=False).lower() == "true"

# ===== LLM API НАСТРОЙКИ =====
# URL API для работы с языковой моделью (по умолчанию DeepSeek прямой endpoint)
API_URL = _get_env("API_URL", "https://api.deepseek.com/v1/chat/completions", log_default=True)

# Модель для использования (например, "deepseek-ai/DeepSeek-R1-0528")
MODEL = os.getenv("MODEL")

# Заголовки для API запросов
API_HEADERS = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {os.getenv('LLM_API_KEY')}"
}

# ===== ВЕБ-ПОИСК (Tavily) =====
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")  # None → тул web_search не регистрируется
TAVILY_URL = _get_env("TAVILY_URL", "https://api.tavily.com/search", log_default=False)
TAVILY_MAX_RESULTS = _get_env("TAVILY_MAX_RESULTS", 5, cast=int, log_default=True)
TAVILY_SEARCH_DEPTH = _get_env("TAVILY_SEARCH_DEPTH", "basic", log_default=True)

# ===== ГОЛОС (MiniMax TTS) =====
# Пустой ключ или voice_id → голосовые ответы выключены, бот отвечает только текстом.
MINIMAX_API_KEY = os.getenv("MINIMAX_API_KEY") or None
MINIMAX_VOICE_ID = os.getenv("MINIMAX_VOICE_ID") or None
MINIMAX_TTS_MODEL = _get_env("MINIMAX_TTS_MODEL", "speech-2.8-hd", log_default=False)
# api-uw.minimax.io — альтернативный endpoint с меньшей задержкой до первого аудио.
MINIMAX_API_BASE = _get_env("MINIMAX_API_BASE", "https://api.minimax.io", log_default=False).rstrip("/")
# Ответ короче порога всегда уходит текстом, даже если модель пометила его [voice].
VOICE_MIN_CHARS = _get_env("VOICE_MIN_CHARS", 35, cast=int, log_default=False)

# ===== Напоминания =====
REMINDER_DB_PATH = _get_env("REMINDER_DB_PATH", "data/reminders.db", log_default=True)
REMINDER_MISFIRE_HOURS = _get_env("REMINDER_MISFIRE_HOURS", 24, cast=int, log_default=True)
# Срок хранения завершённых/отменённых/неподтверждённых записей (дни). Чистка — при старте.
REMINDER_RETENTION_DAYS = _get_env("REMINDER_RETENTION_DAYS", 7, cast=int, log_default=True)

# ===== ЛИМИТЫ ОБРАЩЕНИЙ К LLM (анти-абьюз) =====
PM_DAILY_MSG_CAP = _get_env("PM_DAILY_MSG_CAP", 30, cast=int, log_default=True)
CHAT_DAILY_MSG_CAP = _get_env("CHAT_DAILY_MSG_CAP", 30, cast=int, log_default=True)
USAGE_DB_PATH = _get_env("USAGE_DB_PATH", "data/usage.db", log_default=True)
USAGE_RETENTION_DAYS = _get_env("USAGE_RETENTION_DAYS", 30, cast=int, log_default=True)

# ===== Пинг-лист (список для уведомлений) =====
PING_DB_PATH = _get_env("PING_DB_PATH", "data/ping.db", log_default=True)
PING_COOLDOWN_SECONDS = _get_env("PING_COOLDOWN_SECONDS", 300, cast=int, log_default=True)

NOTES_DB_PATH = _get_env("NOTES_DB_PATH", "data/notes.db", log_default=True)
NOTES_RETENTION_DAYS = _get_env("NOTES_RETENTION_DAYS", 30, cast=int, log_default=True)

# ===== Память беседы =====
# Выключена — сообщения не сохраняются, запросов к модели нет, в ответах память не участвует.
MEMORY_ENABLED = _get_env("MEMORY_ENABLED", "false", log_default=True).strip().lower() == "true"
MEMORY_DB_PATH = _get_env("MEMORY_DB_PATH", "data/memory.db", log_default=False)
# 03:30 МСК — до часов пик DeepSeek (04:00–07:00 МСК по будням), когда цена вдвое выше.
MEMORY_ANALYZE_HOUR = _get_env("MEMORY_ANALYZE_HOUR", 3, cast=int, log_default=False)
MEMORY_ANALYZE_MINUTE = _get_env("MEMORY_ANALYZE_MINUTE", 30, cast=int, log_default=False)
MEMORY_RAW_DAYS = _get_env("MEMORY_RAW_DAYS", 7, cast=int, log_default=False)
# user_id через запятую: их сообщения не сохраняем и фактов о них не храним.
MEMORY_EXCLUDE_IDS: frozenset[int] = frozenset(
    int(part) for part in _get_env("MEMORY_EXCLUDE_IDS", "", log_default=False).split(",") if part.strip()
)

# ===== Влезание в разговор =====
# Работает только при включённой памяти: сообщения для оценки берутся из неё.
INTERJECT_ENABLED = _get_env("INTERJECT_ENABLED", "false", log_default=True).strip().lower() == "true"
# Оценка шутки 0–100, с которой бот её отправляет. Выше — реже и смешнее.
INTERJECT_THRESHOLD = _get_env("INTERJECT_THRESHOLD", 60, cast=int, log_default=False)
# Защита от сбоя, а не лимит реплик: в самый шумный день истории проверок было 165.
INTERJECT_MAX_CHECKS = _get_env("INTERJECT_MAX_CHECKS", 200, cast=int, log_default=False)

# ===== НАСТРОЙКИ ДНЕЙ РОЖДЕНИЯ =====
# Путь к файлу с данными о днях рождения
# По умолчанию ищем файл birthdays.json в папке data относительно корня проекта
BIRTHDAYS_FILE = Path(_get_env("BIRTHDAYS_FILE", Path.cwd() / "data" / "birthdays.json", log_default=True))

# Файл для фиксации последней даты отправки поздравления
LAST_BIRTHDAY_GREETING_FILE = Path(
    _get_env(
        "LAST_BIRTHDAY_GREETING_FILE",
        Path.cwd() / "data" / "cache" / "last_birthday_greeting.txt",
        log_default=True,
    )
)

# ===== НАСТРОЙКИ РАСПИСАНИЯ =====
# Часовой пояс для планировщика (по умолчанию Москва)
TIMEZONE = ZoneInfo(_get_env("TIMEZONE", "Europe/Moscow", log_default=True))

# Время отправки поздравлений (по умолчанию 10:00)
SEND_HOUR = int(_get_env("SEND_HOUR", 10, log_default=True))
SEND_MINUTE = int(_get_env("SEND_MINUTE", 0, log_default=True))

# Пауза между Telegram-пингами пробера дней рождения (сек). ~30/сек — потолок
# рассылки у Telegram; 0.1 (≈10/сек) даёт ~3× запас. См. core.telegram.org/bots/faq.
BIRTHDAY_PROBE_DELAY_SEC = float(_get_env("BIRTHDAY_PROBE_DELAY_SEC", 0.1, log_default=True))

# ===== ПРОМПТЫ =====
# Шаблон промпта для обычного чата
PROMPT_TEMPLATE_CHAT = _get_env("PROMPT_TEMPLATE_CHAT", "", log_default=True)

# Шаблоны промптов для поздравлений
# Active — основной; Former — для отчисленных. Former по умолчанию наследует Active.
PROMPT_TEMPLATE_BIRTHDAY_ACTIVE = _get_env("PROMPT_TEMPLATE_BIRTHDAY_ACTIVE", "", log_default=True)
PROMPT_TEMPLATE_BIRTHDAY_FORMER = _get_env(
    "PROMPT_TEMPLATE_BIRTHDAY_FORMER", PROMPT_TEMPLATE_BIRTHDAY_ACTIVE, log_default=True
)

# ===== НАСТРОЙКИ РАСПИСАНИЯ =====
# Каталог с расписанием. Внутри — подпапки на каждую группу (multi-group режим).
SCHEDULE_GROUPS_DIR = Path(_get_env("SCHEDULE_GROUPS_DIR", Path.cwd() / "data", log_default=True))

# Префикс отображаемого имени группы. Итоговое имя = prefix + код подпапки.
# Пример: prefix="<PREFIX>/", папка "GRP_A" → отображается как "<PREFIX>/GRP_A".
SCHEDULE_GROUP_NAME_PREFIX = _get_env("SCHEDULE_GROUP_NAME_PREFIX", "", log_default=True)

# Кэш для расписания (после парсинга ics)
SCHEDULE_CACHE_FILE = Path(
    _get_env("SCHEDULE_CACHE_FILE", Path.cwd() / "data" / "cache" / "schedule_cache.json", log_default=True)
)

# Время отправки расписания
SCHEDULE_SEND_HOUR = int(_get_env("SCHEDULE_SEND_HOUR", 8, log_default=True))
SCHEDULE_SEND_MINUTE = int(_get_env("SCHEDULE_SEND_MINUTE", 0, log_default=True))

# Включение/выключение рассылки расписания
SCHEDULE_BROADCAST_ENABLED = _get_env("SCHEDULE_BROADCAST_ENABLED", "true", log_default=True).lower() == "true"

# Обновление закреплённого сообщения с расписанием
PINNED_SCHEDULE_ENABLED = _get_env("PINNED_SCHEDULE_ENABLED", "false", log_default=True).lower() == "true"
PINNED_SCHEDULE_UPDATE_HOUR = int(_get_env("PINNED_SCHEDULE_UPDATE_HOUR", 0, log_default=True))
PINNED_SCHEDULE_UPDATE_MINUTE = int(_get_env("PINNED_SCHEDULE_UPDATE_MINUTE", 0, log_default=True))
# Лимит N ближайших учебных дней (дат с парами) в закреплённом сообщении.
PINNED_SCHEDULE_DAYS_AHEAD = int(_get_env("PINNED_SCHEDULE_DAYS_AHEAD", 7, log_default=True))
PINNED_SCHEDULE_MESSAGE_FILE = Path(
    _get_env(
        "PINNED_SCHEDULE_MESSAGE_FILE",
        Path.cwd() / "data" / "cache" / "pinned_schedule_id.txt",
        log_default=True,
    )
)

# ===== Автообновление расписания =====
SCHEDULE_AUTO_UPDATE_ENABLED = _get_env("SCHEDULE_AUTO_UPDATE_ENABLED", "true", log_default=True).lower() == "true"

# Дополнительные часы проверки обновлений расписания (через запятую, напр. "11,15,17").
# Пустая строка — дополнительные проверки отключены.
SCHEDULE_AUTO_REFRESH_HOURS: list[int] = [
    int(h.strip())
    for h in _get_env("SCHEDULE_AUTO_REFRESH_HOURS", "11,15,17", log_default=True).split(",")
    if h.strip().isdigit()
]
SCHEDULE_API_BASE_URL = _get_env("SCHEDULE_API_BASE_URL", "", log_default=True)
SCHEDULE_API_FACULTY_ID = int(_get_env("SCHEDULE_API_FACULTY_ID", 125, log_default=True))
SCHEDULE_API_WEEKS_AHEAD = int(_get_env("SCHEDULE_API_WEEKS_AHEAD", 3, log_default=True))
SCHEDULE_API_HTTP_TIMEOUT = int(_get_env("SCHEDULE_API_HTTP_TIMEOUT", 15, log_default=True))
SCHEDULE_API_LAZY_TTL_MIN = int(_get_env("SCHEDULE_API_LAZY_TTL_MIN", 60, log_default=True))

# Сборка маппинга {code: group_id} по env-переменным SCHEDULE_API_GROUP_<CODE>=<ID>.
SCHEDULE_API_GROUP_IDS: dict[str, int] = {
    name[len("SCHEDULE_API_GROUP_"):]: int(val)
    for name, val in os.environ.items()
    if name.startswith("SCHEDULE_API_GROUP_") and val.isdigit()
}

# ===== Приветствие новых участников беседы =====
WELCOME_ENABLED = _get_env("WELCOME_ENABLED", "true", log_default=True).lower() == "true"
# Гифка (mp4 без звука или .gif). Пустой путь / отсутствующий файл → шлём только текст.
WELCOME_GIF_FILE = Path(
    _get_env("WELCOME_GIF_FILE", Path.cwd() / "data" / "welcome.mp4", log_default=True)
)
