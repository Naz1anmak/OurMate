"""Единый источник правды о доступе к командам: классификация и резолв."""
import logging
from dataclasses import dataclass
from enum import Enum, auto

from aiogram.types import Message

from src.bot.handlers.owner_commands import OWNER_COMMANDS
from src.core.emoji import E
from src.utils.message_log import chat_tag, sender_label

logger = logging.getLogger(__name__)


def is_public_command(text: str) -> bool:
    """Публичные команды: др / пары / пары завтра."""
    return (
        text == "др"
        or text.startswith("др ")
        or text == "пары"
        or text == "пары завтра"
    )


class Audience(Enum):
    """Кому адресована команда."""
    EVERYONE = auto()
    SUBSCRIPTION = auto()
    PUBLIC = auto()
    GROUP_OR_OWNER = auto()
    GROUP_ONLY = auto()
    OWNER = auto()


class DenialReason(Enum):
    """Причина отказа — определяет текст."""
    FOREIGN_GROUP = auto()
    NOT_PRIVILEGED = auto()
    GROUP_ONLY = auto()
    OWNER_ONLY = auto()
    PM_ONLY = auto()


DENIAL_TEXTS: dict[DenialReason, str] = {
    DenialReason.FOREIGN_GROUP: (
        f"{E.CROSS} <b>Эта команда доступна в основной беседе или в ЛС "
        "для пользователей из списка группы.</b>"
    ),
    DenialReason.NOT_PRIVILEGED: (
        f"{E.CROSS} <b>Эта команда доступна только избранным пользователям.</b>"
    ),
    DenialReason.GROUP_ONLY: (
        f"{E.CROSS} <b>Эта команда работает только в беседе.</b>"
    ),
    DenialReason.OWNER_ONLY: (
        f"{E.CROSS} <b>В доступе отказано</b>\n\n"
        "Эта команда доступна только владельцу бота."
    ),
    DenialReason.PM_ONLY: (
        f"{E.CROSS} Эта команда доступна только в личных сообщениях с ботом."
    ),
}


@dataclass(frozen=True)
class Decision:
    """Результат резолва: разрешено, либо отказ с причиной."""
    allowed: bool
    denial: DenialReason | None = None


_ALLOW = Decision(allowed=True, denial=None)


def classify(normalized_text: str) -> Audience | None:
    """Командное слово → требуемая аудитория. None → это не команда (→ LLM)."""
    if normalized_text in ("help", "команды", "напоминания"):
        return Audience.EVERYONE
    if normalized_text in ("отписаться", "подписаться"):
        return Audience.SUBSCRIPTION
    if normalized_text == "обнови расписание":
        return Audience.GROUP_OR_OWNER
    if is_public_command(normalized_text):
        return Audience.PUBLIC
    if normalized_text in ("пинг", "списки"):
        return Audience.GROUP_ONLY
    if normalized_text in OWNER_COMMANDS:
        return Audience.OWNER
    return None


def resolve(audience: Audience, ctx: dict) -> Decision:
    """Чистый резолв доступа. Триггер-гейт групп выполняется ВЫШЕ по потоку."""
    if audience is Audience.EVERYONE:
        return _ALLOW

    if audience is Audience.OWNER:
        if not ctx["is_owner"]:
            return Decision(False, DenialReason.OWNER_ONLY)
        # В логах переписка людей из ЛС — в беседу не отдаём даже по просьбе владельца.
        return Decision(False, DenialReason.PM_ONLY) if ctx["is_group_chat"] else _ALLOW

    if audience is Audience.SUBSCRIPTION:
        if ctx["is_group_chat"]:
            return Decision(False, DenialReason.PM_ONLY)
        if ctx["is_owner"] or ctx["is_whitelisted_private"]:
            return _ALLOW
        return Decision(False, DenialReason.NOT_PRIVILEGED)

    if audience is Audience.GROUP_OR_OWNER:
        # В беседе — как PUBLIC; в ЛС — только владелец (whitelisted не пускаем).
        if ctx["is_group_chat"]:
            if ctx["is_group_main"] or ctx["is_owner"]:
                return _ALLOW
            return Decision(False, DenialReason.FOREIGN_GROUP)
        if ctx["is_owner"]:
            return _ALLOW
        return Decision(False, DenialReason.GROUP_ONLY)

    if audience is Audience.GROUP_ONLY:
        # Только в беседе; в основной беседе или владельцу. Чужая беседа — отказ.
        if not ctx["is_group_chat"]:
            return Decision(False, DenialReason.GROUP_ONLY)
        if ctx["is_group_main"] or ctx["is_owner"]:
            return _ALLOW
        return Decision(False, DenialReason.FOREIGN_GROUP)

    # Audience.PUBLIC
    if ctx["is_group_chat"]:
        if ctx["is_group_main"] or ctx["is_owner"]:
            return _ALLOW
        return Decision(False, DenialReason.FOREIGN_GROUP)
    if ctx["is_owner"] or ctx["is_whitelisted_private"]:
        return _ALLOW
    return Decision(False, DenialReason.NOT_PRIVILEGED)


async def send_denial(message: Message, reason: DenialReason) -> None:
    """Единая отправка отказа по причине. Глушит сбои доставки (как и хендлеры)."""
    logger.info("%s; От %s: отказ '%s' — %s",
                chat_tag(message), sender_label(message), (message.text or "").strip(), reason.name)
    try:
        await message.answer(DENIAL_TEXTS[reason], parse_mode="HTML")
    except Exception as exc:  # noqa: BLE001
        logger.debug("send_denial не доставлен (%s): %s", reason.name, exc)


def detect_trigger(message: Message, bot_username: str, bot_id: int) -> bool:
    """Позвали ли бота: упоминание в тексте или реплай на его сообщение.

    Изолированный узел — точка расширения для будущего keyword-trigger.
    None-guard на reply.from_user: реплай от имени канала / анонимного админа
    приходит без from_user.
    """
    text = message.text or ""
    is_mention = any(token == bot_username for token in text.split())
    reply = message.reply_to_message
    is_reply = bool(reply and reply.from_user and reply.from_user.id == bot_id)
    return is_mention or is_reply
