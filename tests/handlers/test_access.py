import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from src.bot.handlers.access import (
    Audience,
    DenialReason,
    Decision,
    classify,
    resolve,
    is_public_command,
    detect_trigger,
    send_denial,
)


def _ctx(*, is_owner=False, is_group_chat=False, is_group_main=False, is_whitelisted_private=False):
    return {
        "is_owner": is_owner,
        "is_group_chat": is_group_chat,
        "is_group_main": is_group_main,
        "is_whitelisted_private": is_whitelisted_private,
    }


@pytest.mark.parametrize("text,expected", [
    ("help", Audience.EVERYONE),
    ("команды", Audience.EVERYONE),
    ("отписаться", Audience.SUBSCRIPTION),
    ("подписаться", Audience.SUBSCRIPTION),
    ("др", Audience.PUBLIC),
    ("др 12345", Audience.PUBLIC),
    ("др @user", Audience.PUBLIC),
    ("пары", Audience.PUBLIC),
    ("пары завтра", Audience.PUBLIC),
    ("обнови расписание", Audience.GROUP_OR_OWNER),
    ("пинг", Audience.GROUP_ONLY),
    ("списки", Audience.GROUP_ONLY),
    ("напоминания", Audience.EVERYONE),
    ("logs", Audience.OWNER),
    ("full logs", Audience.OWNER),
    ("проверка ссылок", Audience.OWNER),
    ("привет бот", None),
    ("", None),
])
def test_classify(text, expected):
    assert classify(text) == expected


def test_is_public_command_still_exported():
    assert is_public_command("пары") is True
    assert is_public_command("др 5") is True
    assert is_public_command("logs") is False
    assert is_public_command("обнови расписание") is False  # уехала в GROUP_OR_OWNER


# EVERYONE — всегда ALLOW
def test_everyone_always_allowed():
    assert resolve(Audience.EVERYONE, _ctx()) == Decision(True, None)
    assert resolve(Audience.EVERYONE, _ctx(is_group_chat=True)).allowed is True


# OWNER
def test_owner_audience():
    assert resolve(Audience.OWNER, _ctx(is_owner=True)).allowed is True
    # В беседе — отказ даже владельцу: в логах переписка из ЛС.
    d = resolve(Audience.OWNER, _ctx(is_owner=True, is_group_chat=True, is_group_main=True))
    assert d == Decision(False, DenialReason.PM_ONLY)
    d = resolve(Audience.OWNER, _ctx(is_owner=False, is_group_chat=True))
    assert d == Decision(False, DenialReason.OWNER_ONLY)
    d = resolve(Audience.OWNER, _ctx(is_owner=False))  # ЛС посторонний
    assert d == Decision(False, DenialReason.OWNER_ONLY)


# SUBSCRIPTION — ЛС + список/owner; в группе PM_ONLY
def test_subscription_audience():
    assert resolve(Audience.SUBSCRIPTION, _ctx(is_group_chat=True)) == Decision(False, DenialReason.PM_ONLY)
    assert resolve(Audience.SUBSCRIPTION, _ctx(is_owner=True)).allowed is True
    assert resolve(Audience.SUBSCRIPTION, _ctx(is_whitelisted_private=True)).allowed is True
    assert resolve(Audience.SUBSCRIPTION, _ctx()) == Decision(False, DenialReason.NOT_PRIVILEGED)


# PUBLIC — основная беседа / owner-в-любой-группе / whitelisted-ЛС / owner-ЛС
def test_public_audience_group():
    assert resolve(Audience.PUBLIC, _ctx(is_group_chat=True, is_group_main=True)).allowed is True
    assert resolve(Audience.PUBLIC, _ctx(is_group_chat=True, is_owner=True)).allowed is True  # owner в чужой группе
    d = resolve(Audience.PUBLIC, _ctx(is_group_chat=True))  # чужая группа, не owner
    assert d == Decision(False, DenialReason.FOREIGN_GROUP)


def test_public_audience_pm():
    assert resolve(Audience.PUBLIC, _ctx(is_owner=True)).allowed is True
    assert resolve(Audience.PUBLIC, _ctx(is_whitelisted_private=True)).allowed is True
    assert resolve(Audience.PUBLIC, _ctx()) == Decision(False, DenialReason.NOT_PRIVILEGED)


# GROUP_OR_OWNER — в беседе как PUBLIC, в ЛС только владелец
def test_group_or_owner_audience_group():
    assert resolve(Audience.GROUP_OR_OWNER, _ctx(is_group_chat=True, is_group_main=True)).allowed is True
    assert resolve(Audience.GROUP_OR_OWNER, _ctx(is_group_chat=True, is_owner=True)).allowed is True  # owner в чужой группе
    d = resolve(Audience.GROUP_OR_OWNER, _ctx(is_group_chat=True))  # чужая группа, не owner
    assert d == Decision(False, DenialReason.FOREIGN_GROUP)


def test_group_or_owner_audience_pm():
    assert resolve(Audience.GROUP_OR_OWNER, _ctx(is_owner=True)).allowed is True
    # whitelisted в ЛС — НЕ пускаем (в отличие от PUBLIC)
    assert resolve(Audience.GROUP_OR_OWNER, _ctx(is_whitelisted_private=True)) == Decision(False, DenialReason.GROUP_ONLY)
    assert resolve(Audience.GROUP_OR_OWNER, _ctx()) == Decision(False, DenialReason.GROUP_ONLY)


# detect_trigger

def _trigger_msg(text="", reply_from_id=None, reply_present=False, reply_no_user=False):
    reply = None
    if reply_present:
        from_user = None if reply_no_user else SimpleNamespace(id=reply_from_id)
        reply = SimpleNamespace(from_user=from_user)
    return SimpleNamespace(text=text, reply_to_message=reply)


BOT_USERNAME = "@test_bot"
BOT_ID = 777


def test_detect_trigger_mention():
    m = _trigger_msg(text=f"{BOT_USERNAME} пары")
    assert detect_trigger(m, BOT_USERNAME, BOT_ID) is True


def test_detect_trigger_reply_to_bot():
    m = _trigger_msg(reply_present=True, reply_from_id=BOT_ID)
    assert detect_trigger(m, BOT_USERNAME, BOT_ID) is True


def test_detect_trigger_reply_to_other():
    m = _trigger_msg(reply_present=True, reply_from_id=123)
    assert detect_trigger(m, BOT_USERNAME, BOT_ID) is False


def test_detect_trigger_none_text_no_reply():
    m = _trigger_msg(text=None)
    assert detect_trigger(m, BOT_USERNAME, BOT_ID) is False


def test_detect_trigger_reply_without_from_user_does_not_crash():
    # Реплай от имени канала / анонимного админа: from_user is None
    m = _trigger_msg(reply_present=True, reply_no_user=True)
    assert detect_trigger(m, BOT_USERNAME, BOT_ID) is False


@pytest.mark.asyncio
async def test_send_denial_sends_text_for_reason():
    message = AsyncMock()
    message.text = "отписаться"
    message.chat.type = "private"
    message.from_user = SimpleNamespace(username="user", full_name="Test User")
    await send_denial(message, DenialReason.NOT_PRIVILEGED)
    message.answer.assert_awaited_once()
    sent_text = message.answer.await_args.args[0]
    assert "только избранным" in sent_text
    assert message.answer.await_args.kwargs["parse_mode"] == "HTML"


def test_classify_ping():
    assert classify("пинг") == Audience.GROUP_ONLY


def test_ping_in_main_group_allowed():
    assert resolve(Audience.GROUP_ONLY, _ctx(is_group_chat=True, is_group_main=True)) == Decision(True, None)


def test_ping_owner_in_group_allowed():
    assert resolve(Audience.GROUP_ONLY, _ctx(is_group_chat=True, is_owner=True)) == Decision(True, None)


def test_lists_in_private_denied():
    """«списки» — фича только беседы: в ЛС отказ, а не пустой обзор."""
    d = resolve(classify("списки"), _ctx(is_group_chat=False, is_whitelisted_private=True))
    assert d == Decision(False, DenialReason.GROUP_ONLY)


def test_ping_foreign_group_denied():
    d = resolve(Audience.GROUP_ONLY, _ctx(is_group_chat=True))
    assert d == Decision(False, DenialReason.FOREIGN_GROUP)


def test_ping_in_pm_denied():
    d = resolve(Audience.GROUP_ONLY, _ctx())
    assert d == Decision(False, DenialReason.GROUP_ONLY)


@pytest.mark.asyncio
async def test_send_denial_logs_at_info(caplog):
    message = AsyncMock()
    message.text = f"{BOT_USERNAME} обнови расписание"
    message.chat.type = "private"
    message.from_user = SimpleNamespace(username="user", full_name="Test User")
    with caplog.at_level("INFO", logger="src.bot.handlers.access"):
        await send_denial(message, DenialReason.GROUP_ONLY)
    assert any(
        "отказ" in r.message and "GROUP_ONLY" in r.message for r in caplog.records
    )
