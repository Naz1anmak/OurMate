"""Кого имели в виду: реплай, меншен, @ник, ФИО, tg_id или «меня» → user_id.

`resolve_target` ищет среди всех известных боту людей, `resolve_member` — среди участников списка.
"""
from src.utils.text_utils import get_user_id_by_username, find_users_by_fullname


def member_by_id(members: list[dict], user_id: int) -> dict:
    """Полный dict участника из уже загруженного списка (для имени в реплике)."""
    for m in members:
        if m["user_id"] == user_id:
            return m
    return {"user_id": user_id}


_SELF_WORDS = {"я", "меня", "себя", "мне", "мой", "моё", "мое", "свой", "свои", "своё", "свое",
               "me", "myself", "self"}


def is_self_word(who: str) -> bool:
    """«меня/себя/моё…» — ссылка на самого отправителя."""
    return (who or "").strip().lower().strip(".,!?;:") in _SELF_WORDS


def _self_target(tool_context: dict) -> dict:
    return {"user_id": tool_context["user_id"], "username": tool_context.get("username"),
            "name": tool_context.get("first_name")}


def resolve_target(who: str, tool_context: dict, users) -> dict:
    """Возвращает {'user_id':..,'username':..,'name':..} | {'error': 'ambiguous'/'unresolved', ...}.

    'name' — имя аккаунта для неофициального рендера (может быть None)."""
    if is_self_word(who):
        return _self_target(tool_context)
    reply_user = tool_context.get("reply_user")
    if reply_user and reply_user.get("user_id"):
        return {"user_id": reply_user["user_id"], "username": reply_user.get("username"),
                "name": reply_user.get("name")}
    mentioned = tool_context.get("mentioned_users") or []
    if mentioned:
        m = mentioned[0]
        return {"user_id": m["user_id"], "username": m.get("username"), "name": m.get("name")}
    who = (who or "").strip()
    # Числовой tg_id: принимаем, но пометим на проверку членства в беседе.
    digits = who.lstrip("@")
    if digits.isdigit():
        return {"user_id": int(digits), "username": None, "needs_verify": True}
    if who.startswith("@") or (who and " " not in who):
        uid = get_user_id_by_username(who, users)
        if uid is not None:
            u = next((x for x in users if x.user_id == uid), None)
            return {"user_id": uid, "username": who.lstrip("@"),
                    "name": u.name if u else None}
    if who:
        found = find_users_by_fullname(who, users)
        if len(found) == 1 and found[0].user_id is not None:
            return {"user_id": found[0].user_id, "username": found[0].username,
                    "name": found[0].name}
        if len(found) > 1:
            return {"error": "ambiguous",
                    "candidates": [f"{u.last_name} {u.name}".strip() for u in found]}
    return {"error": "unresolved"}


def _member_label(member: dict) -> str:
    """Подпись участника для переспроса: имя и ник, чтобы различить тёзок."""
    name, username = member.get("tg_name"), member.get("username")
    if name and username:
        return f"{name} (@{username})"
    return name or (f"@{username}" if username else str(member["user_id"]))


def resolve_member(who: str, tool_context: dict, members: list[dict], users) -> dict:
    """Кого убрать из списка. В отличие от resolve_target — ищем среди участников:
    по reply/меншену, номеру позиции, username участника, а также @нику/ФИО из ростера."""
    if is_self_word(who):
        return {"user_id": tool_context["user_id"]}
    reply_user = tool_context.get("reply_user")
    if reply_user and reply_user.get("user_id"):
        return {"user_id": reply_user["user_id"]}
    mentioned = tool_context.get("mentioned_users") or []
    if mentioned:
        return {"user_id": mentioned[0]["user_id"]}
    who = (who or "").strip()
    if not who:
        return {"error": "unresolved"}
    digits = who.lstrip("@")
    if digits.isdigit():
        n = int(digits)
        if 1 <= n <= len(members):  # номер позиции в карточке
            return {"user_id": members[n - 1]["user_id"]}
        return {"user_id": n}  # трактуем как сырой tg_id
    # Сопоставляем с участниками списка: по username и по имени аккаунта (tg_name),
    # т.к. в карточке показывается именно tg_name — по нему и просят убрать.
    handle = who.lstrip("@").lower()
    who_l = who.lower()
    hits = []
    for m in members:
        uname = (m.get("username") or "").lower()
        tname = (m.get("tg_name") or "").lower()
        if uname == handle or tname == who_l or (tname and who_l in tname):
            hits.append(m["user_id"])
    uniq = list(dict.fromkeys(hits))
    if len(uniq) == 1:
        return {"user_id": uniq[0]}
    if len(uniq) > 1:
        return {"error": "ambiguous",
                "candidates": [_member_label(member_by_id(members, uid)) for uid in uniq]}
    # @ник / ФИО через ростер ДР
    if who.startswith("@") or " " not in who:
        uid = get_user_id_by_username(who, users)
        if uid is not None:
            return {"user_id": uid}
    found = find_users_by_fullname(who, users)
    if len(found) == 1 and found[0].user_id is not None:
        return {"user_id": found[0].user_id}
    if len(found) > 1:
        return {"error": "ambiguous",
                "candidates": [f"{u.last_name} {u.name}".strip() for u in found]}
    return {"error": "unresolved"}
