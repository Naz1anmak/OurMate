from types import SimpleNamespace

import pytest

from src.utils.message_log import chat_tag, sender_label


@pytest.mark.parametrize(("user", "expected"), [
    (SimpleNamespace(id=1, username="u", full_name="Имя"), "@u (Имя)"),
    (SimpleNamespace(id=1, username=None, full_name="Имя"), "Имя"),
    (SimpleNamespace(id=1, username=None, full_name=""), "1"),
    (None, "?"),
])
def test_sender_label(user, expected):
    assert sender_label(SimpleNamespace(from_user=user)) == expected


@pytest.mark.parametrize(("chat_type", "tag"), [("group", "GR"), ("supergroup", "GR"), ("private", "PM")])
def test_chat_tag(chat_type, tag):
    assert chat_tag(SimpleNamespace(chat=SimpleNamespace(type=chat_type))) == tag
