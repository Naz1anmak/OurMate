from unittest.mock import AsyncMock

import pytest

import src.bot.services.birthday_service as bservice
from src.bot.services.birthday_service import BirthdayService
from src.bot.services.llm_service import LLMServiceError
from src.models.user import User


def _u(uid, **kw):
    d = {"name": f"U{uid}", "birthday": "1.1", "user_id": uid}
    d.update(kw)
    return User.from_dict(d)


def _active(uid, **kw):
    return _u(uid, dm_state="reachable", subscribed=True, **kw)


@pytest.fixture
def llm(monkeypatch):
    """Подменяет LLM и паузы между попытками, чтобы не ходить в сеть и не ждать."""
    request = AsyncMock(return_value="поздравляю")
    monkeypatch.setattr(bservice, "send_birthday_request", request)
    monkeypatch.setattr(bservice, "GREETING_RETRY_DELAYS_SEC", (0, 0))
    monkeypatch.setattr(bservice, "PROMPT_TEMPLATE_BIRTHDAY_ACTIVE", "активный {mentions}")
    monkeypatch.setattr(bservice, "PROMPT_TEMPLATE_BIRTHDAY_FORMER", "бывший {mentions}")
    return request


async def test_split_uses_is_active(llm):
    active = _active(1)
    blocked = _u(2, dm_state="blocked", subscribed=True)
    optout = _u(3, dm_state="reachable", subscribed=False)
    never_started = _u(4, dm_state="never_started", subscribed=True)

    greetings, opted_out, failed = await BirthdayService().generate_birthday_messages(
        [active, blocked, optout, never_started])

    assert {u.user_id for u in opted_out} == {2, 3}  # blocked и отписавшийся — не активны
    assert [u.user_id for u, _ in greetings] == [1, 4]  # диалог с ботом не обязателен
    assert failed == []


async def test_former_gets_own_template(llm):
    await BirthdayService().generate_birthday_messages([_active(1, status="-"), _active(2)])

    assert [c.args[0] for c in llm.await_args_list] == ["активный U2", "бывший U1"]


async def test_retry_then_success(llm):
    llm.side_effect = [LLMServiceError("500"), "ура"]

    greetings, _, failed = await BirthdayService().generate_birthday_messages([_active(1)])

    assert [text for _, text in greetings] == ["ура"]
    assert failed == []


async def test_one_failure_keeps_other_greeting(llm):
    async def request(prompt):
        if "U1" in prompt:
            raise LLMServiceError("api лежит")
        return "ура"
    llm.side_effect = request

    greetings, _, failed = await BirthdayService().generate_birthday_messages([_active(1), _active(2)])

    assert [u.user_id for u, _ in greetings] == [2]
    assert [u.user_id for u, _ in failed] == [1]
    assert llm.await_count == 4  # три попытки на первого, одна на второго


async def test_llm_text_escaped_mention_kept(llm):
    llm.return_value = "@id1, **ура** <3"

    greetings, _, _ = await BirthdayService().generate_birthday_messages([_active(1)])

    text = greetings[0][1]
    assert "<b>ура</b> &lt;3" in text
    assert "tg://user?id=1" in text
