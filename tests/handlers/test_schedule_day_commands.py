"""«пары» и «пары завтра»: блок дня, ближайшие пары при пустом дне, обновление только в беседе."""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun import freeze_time

import src.bot.handlers.chat_commands as cc

TODAY, TOMORROW, NEXT = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 5)
CASES = [("пары", TODAY, "Пары на сегодня", "сегодня"), ("пары завтра", TOMORROW, "Пары на завтра", "завтра")]


@pytest.fixture(autouse=True)
def _frozen():
    with freeze_time(datetime(2026, 3, 2, 9, 0)):
        yield


@pytest.fixture
def service(monkeypatch):
    s = MagicMock()
    s.get_effective_date_with_titles.return_value = (TODAY, "сегодня", "Пары на сегодня")
    s.get_no_pairs_message.side_effect = lambda label: f"нет пар {label}"
    s.format_day_block.side_effect = lambda day, title, icon_common: f"{title}: {day}"
    s.format_next_classes_block.side_effect = lambda day: f"ближайшие {day}"
    monkeypatch.setattr(cc, "schedule_service", s)
    return s


async def _run(text, *, group=True, refresher=None):
    message = AsyncMock()
    message.chat.type = "supergroup" if group else "private"
    message.from_user = SimpleNamespace(id=1, username="u", full_name="U")
    ctx = {"normalized_text": text, "text_for_commands": text, "is_group_chat": group}
    assert await cc.handle_public_commands(message, ctx, SimpleNamespace(schedule_refresher=refresher)) is True
    return [c.args[0] for c in message.answer.await_args_list]


@pytest.mark.parametrize(("text", "day", "title", "label"), CASES)
async def test_day_with_classes(service, text, day, title, label):
    service.get_classes_for_date.return_value = ["пара"]
    assert await _run(text) == [f"{title}: {day}"]
    service.get_classes_for_date.assert_called_once_with(day)


@pytest.mark.parametrize(("text", "day", "title", "label"), CASES)
async def test_empty_day_shows_next_classes(service, text, day, title, label):
    service.get_classes_for_date.return_value = []
    service.get_next_classes_after.return_value = (NEXT, ["пара"])
    assert await _run(text) == [f"нет пар {label}\n\nближайшие {NEXT}"]
    service.get_next_classes_after.assert_called_once_with(day)


@pytest.mark.parametrize(("text", "day", "title", "label"), CASES)
async def test_empty_schedule(service, text, day, title, label):
    service.get_classes_for_date.return_value = []
    service.get_next_classes_after.return_value = (None, [])
    assert await _run(text) == [f"нет пар {label}"]


@pytest.mark.parametrize("text", ["пары", "пары завтра"])
async def test_refresh_in_group_only(service, text):
    service.get_classes_for_date.return_value = ["пара"]
    refresher = AsyncMock()
    refresher.ensure_fresh.return_value = SimpleNamespace(diff_message="изменилось")
    assert (await _run(text, refresher=refresher))[1:] == ["изменилось"]
    refresher.ensure_fresh.assert_awaited_once_with(f"cmd:{text}")

    refresher.ensure_fresh.reset_mock()
    assert len(await _run(text, group=False, refresher=refresher)) == 1
    refresher.ensure_fresh.assert_not_awaited()


@pytest.mark.parametrize("text", ["пары", "пары завтра"])
async def test_refresh_failure_does_not_lose_answer(service, text):
    service.get_classes_for_date.return_value = ["пара"]
    refresher = AsyncMock()
    refresher.ensure_fresh.side_effect = RuntimeError
    assert len(await _run(text, refresher=refresher)) == 1
