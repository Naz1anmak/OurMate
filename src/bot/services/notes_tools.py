"""Тулы списков для tool use и их реестр. Схемы — в notes_schemas, поиск людей — в person_resolver."""
import logging
from html import escape

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from src.bot.services.llm_tools import ToolRegistry, ToolSpec
from src.bot.services.notes_store import notes_store
from src.bot.services import notes_service as ns
from src.bot.services.notes_schemas import (
    ADD_SCHEMA, CLEAR_SCHEMA, CREATE_SCHEMA, DELETE_SCHEMA, MOVE_SCHEMA, REMOVE_SCHEMA,
    SET_NAME_SCHEMA, SET_NOTE_SCHEMA, SHOW_SCHEMA, SWAP_SCHEMA,
)
from src.bot.services.person_resolver import member_by_id, resolve_member, resolve_target
from src.core.emoji import E

logger = logging.getLogger(__name__)


def _foreign(tool_context: dict) -> bool:
    """True — не место для списков (списки только в основной беседе)."""
    return not (tool_context.get("is_group") and tool_context.get("is_group_main"))


async def _find_note(tool_context: dict, store, title: str, *,
                     allow_latest: bool = True) -> tuple[dict | None, dict | None]:
    """(список, None) или (None, ошибка для модели).

    Без названия — самый свежий список беседы (allow_latest): иначе модель при нескольких
    списках сама выбирает «похожий» и правит старую очередь. С названием — точное совпадение,
    затем по части названия («удали список 28 сентября» → «МТПО 28 сентября»): одно
    совпадение — оно, несколько — ambiguous с вариантами, ни одного — not_found с названиями."""
    chat_id = tool_context["chat_id"]
    title = (title or "").strip()
    if not title and allow_latest:
        note = await store.latest_for_chat(chat_id)
        return (note, None) if note else (None, {"ok": False, "error": "not_found"})
    if title:
        note = await store.get_by_title(chat_id, title)
        if note:
            return note, None
    notes = await store.list_for_chat(chat_id)
    needle = title.lower()
    hits = [n for n in notes if needle and needle in n["title"].lower()]
    if len(hits) == 1:
        return hits[0], None
    if len(hits) > 1:
        return None, {"ok": False, "error": "ambiguous", "titles": [n["title"] for n in hits]}
    return None, {"ok": False, "error": "not_found", "titles": [n["title"] for n in notes]}


async def _guarded(title: str, tool_context: dict, store, *,
                   allow_latest: bool = True) -> tuple[dict | None, dict | None]:
    """Список, который отправитель вправе менять: (note, None) или (None, ошибка для модели)."""
    if _foreign(tool_context):
        return None, {"ok": False, "error": "foreign_group"}
    note, err = await _find_note(tool_context, store, title, allow_latest=allow_latest)
    if err:
        return None, err
    if not await ns.may_modify(note, user_id=tool_context["user_id"],
                               is_owner=tool_context["is_owner"],
                               bot=tool_context["bot"]):
        return None, {"ok": False, "error": "forbidden"}
    return note, None


def _roster(users):
    """Список группы. Импорт внутри: birthday_service читает файл при загрузке модуля."""
    if users is not None:
        return users
    from src.bot.services.birthday_service import birthday_service
    return birthday_service.users


async def _refresh_card(tool_context: dict, store, note: dict) -> None:
    """Показать актуальную карточку. Всегда редактируем существующую НА МЕСТЕ
    (карточка может быть закреплена — пересылать нельзя); новую шлём только если
    карточки ещё нет или её удалили из чата."""
    members = await store.members(note["id"])
    text = ns.render_card(note, members)
    kb = ns.card_keyboard(note["id"])
    bot, chat_id = tool_context["bot"], tool_context["chat_id"]
    card_id = note.get("card_message_id")
    if card_id:
        try:
            await bot.edit_message_text(text, chat_id=chat_id, message_id=card_id,
                                        parse_mode="HTML", reply_markup=kb)
            return
        except Exception as exc:  # noqa: BLE001 — карточку удалили/слишком старая → шлём новую
            logger.debug("notes: edit карточки #%s не удался, шлём новую: %s", card_id, exc)
    msg = await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)
    await store.set_card_message(note["id"], msg.message_id)


def _title_tag(note: dict) -> str:
    """Префикс реплики-подтверждения: в каком списке сделано изменение."""
    return f"<b>{escape(note['title'])}</b>: "


def _undo_keyboard(note_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Отменить", callback_data=f"list:undo:{note_id}")]])


async def _invalidate_undo(tool_context: dict, store, note_id: int) -> None:
    """Погасить кнопку прошлого действия (снять клавиатуру с реплики) и очистить снапшот.
    Вызывается перед любым новым изменением списка."""
    snap = await store.get_undo(note_id)
    if snap and snap.get("reply_message_id"):
        try:
            await tool_context["bot"].edit_message_reply_markup(
                chat_id=tool_context["chat_id"], message_id=snap["reply_message_id"],
                reply_markup=None)
        except Exception as exc:  # noqa: BLE001 — реплику могли удалить/слишком старая
            logger.debug("notes: гашение кнопки undo #%s не удалось: %s",
                         snap["reply_message_id"], exc)
    await store.clear_undo(note_id)


async def _post_undo(tool_context: dict, store, note: dict, *, action: str,
                     members_before: list[dict], summary: str) -> None:
    """Снять снапшот, отправить реплику-подтверждение с кнопкой «Отменить»."""
    await _invalidate_undo(tool_context, store, note["id"])  # гасим прежнюю кнопку
    await store.set_undo(note["id"], action=action,
                         author_id=tool_context["user_id"], members=members_before)
    bot, chat_id = tool_context["bot"], tool_context["chat_id"]
    msg = await bot.send_message(
        chat_id, summary, parse_mode="HTML", reply_markup=_undo_keyboard(note["id"]),
        reply_to_message_id=tool_context.get("command_message_id"))
    await store.attach_undo_reply(note["id"], msg.message_id)


async def create_list(title: str, *, tool_context: dict, store=notes_store) -> dict:
    if _foreign(tool_context):
        return {"ok": False, "error": "foreign_group"}
    title = (title or "").strip()
    if not title:
        return {"ok": False, "error": "empty_title"}
    chat_id = tool_context["chat_id"]
    if await store.get_by_title(chat_id, title):
        return {"ok": False, "error": "exists"}
    nid = await store.create(chat_id=chat_id, title=title,
                             author_id=tool_context["user_id"], formal=False)
    if nid is None:  # гонка: создали параллельно
        return {"ok": False, "error": "exists"}
    # Сообщение-выбор формата; оно же станет карточкой после выбора (Task 11).
    msg = await tool_context["bot"].send_message(
        chat_id, f"Список «{escape(title)}» — какой формат?",
        parse_mode="HTML", reply_markup=ns.format_keyboard(nid))
    await store.set_card_message(nid, msg.message_id)
    note = f"[создан список «{title}» #{nid}, ждёт выбора формата]"
    return {"ok": True, "id": nid, "_silent": True, "_context_note": note}


async def show_list(title: str = "", *, tool_context: dict, store=notes_store) -> dict:
    if _foreign(tool_context):
        return {"ok": False, "error": "foreign_group"}
    note, err = await _find_note(tool_context, store, title)
    if err:
        return err
    # Карточка уже есть в чате — не плодим новую с кнопками, просто указываем на неё
    # коротким reply. Новую карточку шлём только если её нет/удалили.
    card_id = note.get("card_message_id")
    if card_id:
        try:
            await tool_context["bot"].send_message(
                tool_context["chat_id"], f"{E.POINT_UP} Вот", parse_mode="HTML",
                reply_to_message_id=card_id)
            return {"ok": True, "id": note["id"], "_silent": True,
                    "_context_note": f"[указал reply на карточку «{note['title']}»]"}
        except Exception as exc:  # noqa: BLE001 — карточку удалили → пришлём заново ниже
            logger.debug("notes: reply на карточку #%s не удался: %s", card_id, exc)
    await _refresh_card(tool_context, store, note)
    return {"ok": True, "id": note["id"], "_silent": True,
            "_context_note": f"[показана карточка списка «{note['title']}»]"}


async def _fetch_chat_user(tool_context: dict, user_id: int):
    """Для добавления по сырому tg_id: вернуть объект user из getChatMember
    (там есть full_name/username) или None, если человека нет в беседе."""
    try:
        m = await tool_context["bot"].get_chat_member(tool_context["chat_id"], user_id)
        if getattr(m, "status", None) in ("left", "kicked"):
            return None
        return getattr(m, "user", None)
    except Exception as exc:  # noqa: BLE001
        logger.debug("notes: get_chat_member(%s) не удался: %s", user_id, exc)
        return None


async def add_to_list(title: str = "", who: str = "", position: int = 0, note_text: str = "",
                      *, tool_context: dict, store=notes_store, users=None) -> dict:
    if _foreign(tool_context):
        return {"ok": False, "error": "foreign_group"}
    note, err = await _find_note(tool_context, store, title)
    if err:
        return err
    target = resolve_target(who, tool_context, _roster(users))
    if "error" in target:
        # @ник резолвится только через ростер ДР (Bot API не даёт username→id);
        # для остальных надёжный путь — реплай на сообщение человека.
        hint = ("Ответь (reply) на сообщение этого человека и повтори «добавь его в список», "
                "либо пришли его числовой tg_id — так я смогу его добавить."
                if target["error"] == "unresolved" else None)
        return {"ok": False, "error": target["error"],
                "candidates": target.get("candidates"), "hint": hint}
    # Добавить СЕБЯ может кто угодно; другого — только автор/админ беседы.
    is_self = target["user_id"] == tool_context["user_id"]
    if not is_self and not await ns.may_modify(note, user_id=tool_context["user_id"],
                                               is_owner=tool_context["is_owner"],
                                               bot=tool_context["bot"]):
        return {"ok": False, "error": "forbidden"}
    if target.get("needs_verify"):
        u = await _fetch_chat_user(tool_context, target["user_id"])
        if u is None:
            return {"ok": False, "error": "unresolved",
                    "hint": "Пользователь с таким id не найден в этой беседе."}
        # Из getChatMember забираем ник и имя аккаунта — чтобы в карточке было имя, а не цифры.
        target["username"] = getattr(u, "username", None)
        target["name"] = getattr(u, "full_name", None)
    await _invalidate_undo(tool_context, store, note["id"])  # гасим прежнюю кнопку
    added = await store.add_member(note["id"], user_id=target["user_id"],
                                   username=target.get("username"),
                                   tg_name=target.get("name"))
    try:
        pos = int(position)
    except (TypeError, ValueError):
        pos = 0
    if pos >= 1:  # «добавь на N место» — сразу ставим на нужную позицию
        await store.move_member(note["id"], target["user_id"], pos)
    if (note_text or "").strip():  # примечание сразу при добавлении
        await store.set_note(note["id"], target["user_id"], note_text.strip())
    await _refresh_card(tool_context, store, note)
    verb = "добавлен" if added else "уже в списке"
    return {"ok": True, "id": note["id"], "_silent": True,
            "_context_note": f"[в список «{note['title']}»: пользователь {verb}]"}


async def remove_from_list(title: str = "", who: str = "", *, tool_context: dict,
                           store=notes_store, users=None) -> dict:
    note, err = await _guarded(title, tool_context, store)
    if err:
        return err
    members = await store.members(note["id"])
    target = resolve_member(who, tool_context, members, _roster(users))
    if "error" in target:
        return {"ok": False, "error": target["error"],
                "candidates": target.get("candidates")}
    removed = await store.remove_member(note["id"], target["user_id"])
    if not removed:
        return {"ok": False, "error": "not_member"}
    await _refresh_card(tool_context, store, note)
    name = ns.plain_name(member_by_id(members, target["user_id"]), formal=bool(note.get("formal")))
    await _post_undo(tool_context, store, note, action="remove",
                     members_before=members, summary=f"{_title_tag(note)}Убран: {name}")
    return {"ok": True, "id": note["id"], "_silent": True,
            "_context_note": f"[из списка «{note['title']}» убран участник]"}


async def move_in_list(title: str = "", who: str = "", position: int = 0, *, tool_context: dict,
                       store=notes_store, users=None) -> dict:
    note, err = await _guarded(title, tool_context, store)
    if err:
        return err
    members = await store.members(note["id"])
    try:
        pos = int(position)
    except (TypeError, ValueError):
        pos = 0
    if pos < 1:
        return {"ok": False, "error": "bad_position"}
    target = resolve_member(who, tool_context, members, _roster(users))
    if "error" in target:
        return {"ok": False, "error": target["error"],
                "candidates": target.get("candidates")}
    moved = await store.move_member(note["id"], target["user_id"], pos)
    if not moved:
        return {"ok": False, "error": "not_member"}
    await _refresh_card(tool_context, store, note)
    name = ns.plain_name(member_by_id(members, target["user_id"]), formal=bool(note.get("formal")))
    await _post_undo(tool_context, store, note, action="move",
                     members_before=members, summary=f"{_title_tag(note)}{name} → на {pos} место")
    return {"ok": True, "id": note["id"], "_silent": True,
            "_context_note": f"[в списке «{note['title']}» участник перемещён на позицию {pos}]"}


async def swap_in_list(title: str = "", a: str = "", b: str = "", *, tool_context: dict,
                       store=notes_store, users=None) -> dict:
    note, err = await _guarded(title, tool_context, store)
    if err:
        return err
    members = await store.members(note["id"])
    ta = resolve_member(a, tool_context, members, _roster(users))
    tb = resolve_member(b, tool_context, members, _roster(users))
    for t in (ta, tb):
        if "error" in t:
            return {"ok": False, "error": t["error"], "candidates": t.get("candidates")}
    if not await store.swap_members(note["id"], ta["user_id"], tb["user_id"]):
        return {"ok": False, "error": "not_member"}
    await _refresh_card(tool_context, store, note)
    na = ns.plain_name(member_by_id(members, ta["user_id"]), formal=bool(note.get("formal")))
    nb = ns.plain_name(member_by_id(members, tb["user_id"]), formal=bool(note.get("formal")))
    await _post_undo(tool_context, store, note, action="swap",
                     members_before=members, summary=f"{_title_tag(note)}Поменяны местами: {na} ↔ {nb}")
    return {"ok": True, "id": note["id"], "_silent": True,
            "_context_note": f"[в списке «{note['title']}» двое поменяны местами]"}


async def _member_prep(title, who, tool_context, store, users):
    """Гейт для операций над участником (имя/примечание): вернуть (note, user_id, None)
    или (None, None, err). СВОИ данные меняет любой; чужие — автор списка/админ беседы."""
    if _foreign(tool_context):
        return None, None, {"ok": False, "error": "foreign_group"}
    note, err = await _find_note(tool_context, store, title)
    if err:
        return None, None, err
    members = await store.members(note["id"])
    # who пустой и не reply/mention → по умолчанию сам отправитель («измени моё имя»).
    if not (who or "").strip() and not tool_context.get("reply_user") \
            and not tool_context.get("mentioned_users"):
        target = {"user_id": tool_context["user_id"]}
    else:
        target = resolve_member(who, tool_context, members, _roster(users))
    if "error" in target:
        return None, None, {"ok": False, "error": target["error"],
                            "candidates": target.get("candidates")}
    uid = target["user_id"]
    if not await store.is_member(note["id"], uid):
        return None, None, {"ok": False, "error": "not_member"}
    is_self = uid == tool_context["user_id"]
    if not is_self and not await ns.may_modify(note, user_id=tool_context["user_id"],
                                               is_owner=tool_context["is_owner"],
                                               bot=tool_context["bot"]):
        return None, None, {"ok": False, "error": "forbidden"}
    return note, uid, None


async def set_member_name(title: str = "", who: str = "", name: str = "", *, tool_context: dict,
                          store=notes_store, users=None) -> dict:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "empty_name"}
    note, uid, err = await _member_prep(title, who, tool_context, store, users)
    if err:
        return err
    await store.set_name(note["id"], uid, name)
    await _refresh_card(tool_context, store, note)
    return {"ok": True, "id": note["id"], "_silent": True,
            "_context_note": f"[в списке «{note['title']}» задано имя участника]"}


async def set_member_note(title: str = "", who: str = "", note_text: str = "", *, tool_context: dict,
                          store=notes_store, users=None) -> dict:
    note, uid, err = await _member_prep(title, who, tool_context, store, users)
    if err:
        return err
    await store.set_note(note["id"], uid, (note_text or "").strip())
    await _refresh_card(tool_context, store, note)
    return {"ok": True, "id": note["id"], "_silent": True,
            "_context_note": f"[в списке «{note['title']}» задано примечание участника]"}


async def delete_list(title: str, *, tool_context: dict, store=notes_store) -> dict:
    # Без названия свежий список не подставляем — удаление/очистка только по явному названию
    # (можно частичному: кнопка подтверждения всё равно покажет полное).
    note, err = await _guarded(title, tool_context, store, allow_latest=False)
    if err:
        return err
    await _invalidate_undo(tool_context, store, note["id"])  # гасим прежнюю кнопку undo
    await tool_context["bot"].send_message(
        tool_context["chat_id"],
        f"{E.CROSS} Удалить список «{escape(note['title'])}»?",
        parse_mode="HTML", reply_markup=ns.confirm_keyboard(note["id"], "del", "keep"))
    return {"ok": True, "id": note["id"], "_silent": True,
            "_context_note": f"[предложено удаление списка «{note['title']}», ждёт подтверждения]"}


async def clear_list(title: str, *, tool_context: dict, store=notes_store) -> dict:
    # Без названия свежий список не подставляем — удаление/очистка только по явному названию
    # (можно частичному: кнопка подтверждения всё равно покажет полное).
    note, err = await _guarded(title, tool_context, store, allow_latest=False)
    if err:
        return err
    await _invalidate_undo(tool_context, store, note["id"])  # гасим прежнюю кнопку undo
    await tool_context["bot"].send_message(
        tool_context["chat_id"],
        f"{E.CROSS} Очистить список «{escape(note['title'])}» (убрать всех участников)?",
        parse_mode="HTML", reply_markup=ns.confirm_keyboard(note["id"], "clr", "keepall"))
    return {"ok": True, "id": note["id"], "_silent": True,
            "_context_note": f"[предложена очистка списка «{note['title']}», ждёт подтверждения]"}


def build_notes_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register("create_list", ToolSpec(schema=CREATE_SCHEMA, func=create_list, gate=None))
    reg.register("show_list", ToolSpec(schema=SHOW_SCHEMA, func=show_list, gate=None))
    reg.register("add_to_list", ToolSpec(schema=ADD_SCHEMA, func=add_to_list, gate=None))
    reg.register("remove_from_list",
                 ToolSpec(schema=REMOVE_SCHEMA, func=remove_from_list, gate=None))
    reg.register("move_in_list", ToolSpec(schema=MOVE_SCHEMA, func=move_in_list, gate=None))
    reg.register("swap_in_list", ToolSpec(schema=SWAP_SCHEMA, func=swap_in_list, gate=None))
    reg.register("set_member_name",
                 ToolSpec(schema=SET_NAME_SCHEMA, func=set_member_name, gate=None))
    reg.register("set_member_note",
                 ToolSpec(schema=SET_NOTE_SCHEMA, func=set_member_note, gate=None))
    reg.register("delete_list", ToolSpec(schema=DELETE_SCHEMA, func=delete_list, gate=None))
    reg.register("clear_list", ToolSpec(schema=CLEAR_SCHEMA, func=clear_list, gate=None))
    return reg
