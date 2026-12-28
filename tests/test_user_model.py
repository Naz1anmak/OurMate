import pytest

from src.models.user import User, DmState


def _base(**kw) -> dict:
    data = {"name": "Иван Иванов", "birthday": "1.1"}
    data.update(kw)
    return data


def test_defaults_for_minimal_entry():
    u = User.from_dict(_base())
    assert u.dm_state == DmState.UNKNOWN
    assert u.subscribed is True
    assert u.is_active is False  # без user_id не поздравляем
    u.user_id = 10
    assert u.is_active is True  # поздравления включены по умолчанию


@pytest.mark.parametrize("dm_state,expected", [
    (DmState.UNKNOWN, True),
    (DmState.REACHABLE, True),
    (DmState.NEVER_STARTED, True),
    (DmState.BLOCKED, False),
    (DmState.DEACTIVATED, False),
])
def test_is_active_unless_refused(dm_state, expected):
    u = User.from_dict(_base(user_id=10))
    u.dm_state = dm_state
    assert u.is_active is expected
    u.subscribed = False
    assert u.is_active is False


def test_legacy_flag_ignored():
    # Старый interacted_with_bot больше не читается — трактуется как минимальная запись.
    u = User.from_dict(_base(interacted_with_bot=True))
    assert u.dm_state == DmState.UNKNOWN
    assert u.subscribed is True


def test_new_format_roundtrip_drops_legacy_flag():
    u = User.from_dict(_base(dm_state="blocked", subscribed=True, user_id=10))
    assert u.dm_state == DmState.BLOCKED
    d = u.to_dict()
    assert d["dm_state"] == "blocked"
    assert d["subscribed"] is True
    assert "interacted_with_bot" not in d


def test_unknown_dm_state_value_falls_back():
    u = User.from_dict(_base(dm_state="garbage"))
    assert u.dm_state == DmState.UNKNOWN
