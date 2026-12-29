"""user_id подхватывается по нику из сообщений основной беседы."""
from types import SimpleNamespace

import pytest

import src.bot.services.birthday_service as bs
from src.models.user import User


@pytest.fixture
def service(monkeypatch):
    s = bs.BirthdayService.__new__(bs.BirthdayService)
    s.users = [
        User.from_dict({"name": "Иван Иванович", "birthday": "1.1", "username": "Ivan_I", "user_id": None}),
        User.from_dict({"name": "Пётр Петрович", "birthday": "2.2", "username": "petr", "user_id": 5}),
        User.from_dict({"name": "Анна Андреевна", "birthday": "3.3", "user_id": None}),
    ]
    s.saves = 0

    def save():
        s.saves += 1
    monkeypatch.setattr(s, "save_users", save)
    return s


def test_links_by_username_case_insensitive(service):
    assert service.link_user_id(77, "ivan_i") is service.users[0]
    assert service.users[0].user_id == 77
    assert service.users[0].is_active
    assert service.saves == 1


@pytest.mark.parametrize(("user_id", "username"), [
    (77, None),        # ника нет — сопоставлять не с чем
    (77, "stranger"),  # ника нет в списке
    (77, "petr"),      # ID уже известен, не перезаписываем
    (5, "ivan_i"),     # этот ID уже закреплён за другим
])
def test_does_not_link(service, user_id, username):
    before = [u.user_id for u in service.users]
    assert service.link_user_id(user_id, username) is None
    assert [u.user_id for u in service.users] == before
    assert service.saves == 0


@pytest.mark.parametrize(("chat_id", "expected"), [(-100, [(77, "ivan_i")]), (-200, [])])
async def test_only_main_chat_links(monkeypatch, chat_id, expected):
    import src.bot.handlers.chat as chat

    calls = []
    monkeypatch.setattr(chat, "CHAT_ID", -100)
    monkeypatch.setattr(chat.birthday_service, "link_user_id", lambda *a: calls.append(a))

    async def no_bot(_bot):
        raise RuntimeError
    monkeypatch.setattr(chat, "get_cached_bot_identity", no_bot)
    monkeypatch.setattr(chat, "get_cached_bot_info", lambda: None)

    await chat.on_mention_or_reply(SimpleNamespace(
        text=None, bot=None, chat=SimpleNamespace(type="supergroup", id=chat_id),
        from_user=SimpleNamespace(id=77, username="ivan_i")), app=None)
    assert calls == expected
