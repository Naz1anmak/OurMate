"""Обработчики команд для чата (общие для PM и групп)."""
import logging
from datetime import datetime, date, timedelta
from typing import TYPE_CHECKING, Callable
from aiogram.types import Message
from src.bot.app_context import AppContext
from src.config.settings import OWNER_CHAT_ID, TIMEZONE
from src.bot.services.birthday_service import birthday_service
from src.bot.services.schedule_service import schedule_service
from src.bot.services.reminder_store import reminder_store
from src.bot.services import reminder_service as rs
from src.utils.date_utils import format_birthday_date
from src.utils.message_log import chat_tag, sender_label
from src.core.emoji import E
from src.bot.services.ping_store import ping_store
from src.bot.services import ping_service
from src.bot.services.notes_store import notes_store
from src.bot.services import notes_service

if TYPE_CHECKING:
    from src.bot.services.schedule_refresher import ScheduleRefresher

logger = logging.getLogger(__name__)


async def handle_help_command(message: Message, normalized_text: str) -> bool:
    help_commands = {"help", "команды"}
    if normalized_text not in help_commands:
        return False

    logger.info("%s; От %s: запрос '%s'", chat_tag(message), sender_label(message), normalized_text)

    base_help = (
        "<b>Доступные команды:</b>\n\n"
        "• <code>др</code> — ближайший день рождения\n"
        "• <code>др &lt;id&gt;</code> или <code>др @username</code> — дата дня рождения по id или username\n"
        "• <code>пары</code> — пары на сегодня\n"
        "• <code>пары завтра</code> — пары на завтра\n"
        "• <code>обнови расписание</code> — обновить расписание и закреп\n"
        "• <code>пинг</code> — список для уведомлений (вступить/выйти кнопками)\n"
        "• <code>списки</code> — общие списки/очереди (запись кнопкой, примечание реплаем)\n"
        "• <code>напоминания</code> — список активных напоминаний\n"
        "• <code>@all</code> — позвать всех из списка (в беседе, без упоминания бота)\n"
        "• <code>отписаться</code> / <code>подписаться</code> — отключить или включить поздравления (в ЛС с ботом)\n"
        "• <code>help</code> или <code>команды</code> — справка по командам\n\n"
        f"<i>{E.INFO} В беседе команды работают при упоминании бота или ответе на его сообщение.</i>\n"
        f"<i>{E.IDEA} В ЛС команды доступны владельцу и пользователям из списка группы.</i>\n"
    )

    if message.from_user.id == OWNER_CHAT_ID:
        admin_block = (
            "\n<b>Админские команды:</b>\n"
            "• <code>logs</code> — логи бота\n"
            "• <code>full logs</code> — полные логи\n"
            "• <code>проверка ссылок</code> — диагностика ссылок/активации"
        )
        await message.answer(base_help + admin_block, parse_mode="HTML")
    else:
        await message.answer(base_help, parse_mode="HTML")
    return True

async def handle_subscription_command(message: Message, normalized_text: str) -> bool:
    """«отписаться» / «подписаться» — единственные, кто меняет согласие на поздравления."""
    if normalized_text not in ("отписаться", "подписаться"):
        return False

    subscribe = normalized_text == "подписаться"
    logger.info("PM; От %s: запрос '%s'", sender_label(message), normalized_text)

    user = birthday_service.find_user(message.from_user.id)
    if user is None:
        logger.info("PM; Бот: пользователь %s не найден в списке пользователей", sender_label(message))
        await message.answer(f"{E.CROSS} Вы не найдены в списке пользователей.", parse_mode="HTML")
        return True

    changed = birthday_service.set_subscribed(user, subscribe)

    if subscribe:
        head = f"{E.CHECK} Поздравления включены." if changed else f"{E.INFO_ALT} Поздравления и так включены."
        hint = "Чтобы отключить, напишите <code>отписаться</code>."
    else:
        head = f"{E.CHECK} Вы отписались от поздравлений." if changed else f"{E.INFO_ALT} Вы и так не подписаны на поздравления."
        hint = "Чтобы включить снова, напишите <code>подписаться</code>."
    await message.answer(f"{head}\n\n{hint}", parse_mode="HTML")
    return True

async def _answer_schedule_day(
    message: Message, ctx: dict, refresher: "ScheduleRefresher | None", command: str,
    get_day: Callable[[], tuple[date, str, str]],
) -> None:
    """Ответ на «пары» / «пары завтра»: блок дня, а если пар нет — ближайшие.

    get_day → (дата, подпись для «нет пар», заголовок); зовём после обновления расписания,
    потому что «актуальный день» зависит от времени последней пары.
    """
    logger.info("%s; От %s: запрос '%s'", chat_tag(message), sender_label(message), command)
    refresh_result = None
    if refresher is not None and ctx["is_group_chat"]:
        try:
            refresh_result = await refresher.ensure_fresh(f"cmd:{command}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("ensure_fresh из '%s' упал: %s", command, exc)

    day, day_label, title = get_day()
    if schedule_service.get_classes_for_date(day):
        text = schedule_service.format_day_block(day, title, icon_common=str(E.NO_CLASS_BOOKS))
    else:
        text = schedule_service.get_no_pairs_message(day_label)
        next_date, next_events = schedule_service.get_next_classes_after(day)
        if next_date and next_events:
            text = f"{text}\n\n{schedule_service.format_next_classes_block(next_date)}"
    await message.answer(text, parse_mode="HTML")

    if refresh_result is not None and refresh_result.diff_message:
        try:
            await message.answer(refresh_result.diff_message, parse_mode="HTML")
        except Exception as exc:  # noqa: BLE001
            logger.debug("Не удалось отправить diff после '%s': %s", command, exc)


async def handle_public_commands(message: Message, ctx: dict, app: AppContext) -> bool:
    schedule_refresher = app.schedule_refresher
    normalized_text = ctx["normalized_text"]
    text_for_commands = ctx["text_for_commands"]

    if normalized_text == "др":
        logger.info(f"{chat_tag(message)}; От {sender_label(message)}: запрос 'др'")

        notification = birthday_service.get_next_birthday_notification(TIMEZONE)

        if notification:
            await message.bot.send_message(
                message.chat.id,
                notification,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        else:
            await message.answer("Нет данных о следующем дне рождения")
        return True

    if normalized_text.startswith("др "):
        parts = text_for_commands.strip().split()
        target_id = None
        target_username = None

        if len(parts) >= 2:
            arg = parts[1]
            if arg.isdigit():
                target_id = int(arg)
            else:
                target_username = arg.lstrip("@")

        if target_id is None:
            lookup = target_username or ""
            if not lookup:
                logger.info(f"{chat_tag(message)}; От {sender_label(message)}: запрос 'др' без аргумента")
                await message.answer("Укажи user_id или @username (др 123456 или др @user). Команда срабатывает по упоминанию бота или ответу на его сообщение.")
                return True
            found_user = next(
                (u for u in birthday_service.users if u.username and u.username.lower() == lookup.lower()),
                None,
            )
            logger.info(f"{chat_tag(message)}; От {sender_label(message)}: запрос 'др @{lookup}'")
        else:
            found_user = birthday_service.find_user(target_id)
            logger.info(f"{chat_tag(message)}; От {sender_label(message)}: запрос 'др {target_id}'")

        search_value = str(target_id) if target_id is not None else f"@{lookup}"
        if found_user:
            pretty_date = format_birthday_date(found_user.birthday)
            username_info = f" (@{found_user.username})" if found_user.username else ""
            await message.answer(
                f"{found_user.mention_html()}{username_info} отмечает день рождения {pretty_date}",
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        else:
            logger.info(
                f"{chat_tag(message)}; Бот: пользователь не найден в списке дней рождения по запросу '{search_value}' (запрос от {sender_label(message)})"
            )
            await message.answer("Пользователь не найден в списке дней рождения.")
        return True

    if normalized_text == "пары":
        await _answer_schedule_day(
            message, ctx, app.schedule_refresher, "пары",
            lambda: schedule_service.get_effective_date_with_titles(TIMEZONE))
        return True

    if normalized_text == "пары завтра":
        await _answer_schedule_day(
            message, ctx, app.schedule_refresher, "пары завтра",
            lambda: (datetime.now(TIMEZONE).date() + timedelta(days=1), "завтра", "Пары на завтра"))
        return True

    if normalized_text == "обнови расписание":
        logger.info(f"{chat_tag(message)}; От {sender_label(message)}: запрос 'обнови расписание'")

        reply = await message.answer("⌛ <i>Обновляю расписание…</i>", parse_mode="HTML")
        if schedule_refresher is None:
            await message.bot.edit_message_text(
                "⚠️ Автообновление расписания не настроено.",
                chat_id=message.chat.id, message_id=reply.message_id, parse_mode="HTML",
            )
            return True

        try:
            result = await schedule_refresher.force_refresh("cmd:обнови расписание")
        except Exception as exc:  # noqa: BLE001
            logger.warning("force_refresh из команды упал: %s", exc)
            result = None

        if result is None or (not result.updated_groups and result.failed_groups):
            # полный провал
            from src.bot.services.schedule_parser import load_schedule
            link_code = sorted(schedule_refresher.group_ids.keys())[0] if schedule_refresher.group_ids else None
            link = "—"
            stamp = "—"
            if link_code:
                today = datetime.now(TIMEZONE).date()
                monday = today - timedelta(days=today.weekday())
                link = schedule_refresher.client.public_url(schedule_refresher.group_ids[link_code], monday)
                fetched, _events = load_schedule(link_code)
                if fetched:
                    stamp = fetched.strftime("%d.%m %H:%M")
            text = (
                f"⚠️ <a href=\"{link}\">Расписание</a> недоступно, "
                f"остался прошлый снимок (от {stamp})."
            )
            await message.bot.edit_message_text(
                text, chat_id=message.chat.id, message_id=reply.message_id,
                parse_mode="HTML", disable_web_page_preview=True,
            )
            return True

        text_parts: list[str] = []
        if result.diff_message:
            text_parts.append(result.diff_message)
        else:
            text_parts.append(f"{E.CHECK} Готово, расписание не изменилось.")
        if result.failed_groups:
            text_parts.append(f"❗️ Не удалось обновить: {', '.join(result.failed_groups)}")

        await message.bot.edit_message_text(
            "\n\n".join(text_parts),
            chat_id=message.chat.id, message_id=reply.message_id,
            parse_mode="HTML", disable_web_page_preview=True,
        )

        try:
            await app.pinned_scheduler.update_now()
        except Exception as exc:  # noqa: BLE001
            logger.warning("pinned.update_now после команды упал: %s", exc)
        return True

    return False


async def handle_reminders_command(message: Message) -> bool:
    """Слово-команда «напоминания»: детерминированный список (в группе — беседы, в ЛС — личные)."""
    now = datetime.now(TIMEZONE)
    is_group = message.chat.type in ("group", "supergroup")
    if is_group:
        items = await reminder_store.list_pending_for_chat(message.chat.id)
        header = "Напоминания беседы"
    else:
        items = await reminder_store.list_pending_for_author(message.from_user.id)
        header = "Твои напоминания"
    await message.answer(rs.render_list(items, header=header, now=now),
                         parse_mode="HTML", disable_web_page_preview=True)
    return True


async def handle_lists_command(message: Message) -> None:
    """Слово-команда «списки»: детерминированный обзор списков беседы (только основная беседа)."""
    chat_id = message.chat.id
    notes = await notes_store.list_for_chat(chat_id)
    logger.info("GR; От %s: команда 'списки' (%d шт.)", sender_label(message), len(notes))
    await message.answer(notes_service.render_overview(notes), parse_mode="HTML")


async def handle_ping_command(message: Message) -> None:
    """Команда `пинг`: панель со счётчиком и кнопками вступления/выхода. Никого не зовёт."""
    count = await ping_store.count(message.chat.id)
    logger.info("GR; От %s: команда 'пинг' (в списке: %d)", sender_label(message), count)
    await message.answer(
        ping_service.panel_text(count),
        reply_markup=ping_service.panel_keyboard(),
        parse_mode="HTML",
    )


async def handle_ping_all(message: Message) -> None:
    """Триггер `@all`: пинг всех участников пинг-листа этой беседы (с кулдауном)."""
    chat_id = message.chat.id
    who = sender_label(message)
    members = await ping_store.list_members(chat_id)
    if not members:
        logger.info("GR; От %s: @all — список пуст", who)
        await message.answer(
            f"{E.REMINDER} Список пуст. Наберите <code>пинг</code>, чтобы вступить.",
            parse_mode="HTML",
        )
        return
    remaining = ping_service.cooldown_remaining(chat_id)
    if remaining > 0:
        mins = int(remaining // 60) + 1
        logger.info("GR; От %s: @all — кулдаун, осталось ~%d мин", who, mins)
        await message.answer(
            f"{E.THINK_HOURGLASS} Недавно уже звали. Подождите ~{mins} мин.",
            parse_mode="HTML",
        )
        return
    logger.info("GR; От %s: @all → пинг %d участникам", who, len(members))
    for text in ping_service.build_ping_messages(members):
        await message.answer(text, parse_mode="HTML")
    ping_service.mark_fired(chat_id)
