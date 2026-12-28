import json
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun import freeze_time

from src.bot.services.schedule_parser import save_schedule
from src.bot.services.schedule_client import ScheduleError
from src.bot.services.schedule_refresher import ScheduleRefresher
from src.bot.services.schedule_service import ScheduleEvent
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Moscow")
FIXTURE_RAW = [
    {
        "subject": "Subject A", "time_start": "10:00", "time_end": "11:40",
        "auditories": [{"name": "101", "building": {"name": "B-1"}}],
        "typeObj": {"name": "Лекции"}, "__date": "2026-05-26",
    }
]


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    # SCHEDULE_GROUPS_DIR в refresher НЕ патчим — он там больше не импортируется
    # (источник правды для списка групп = env-конфиг self.group_ids, не диск).
    monkeypatch.setattr("src.bot.services.schedule_parser.SCHEDULE_GROUPS_DIR", tmp_path)
    monkeypatch.setattr("src.bot.services.schedule_service.SCHEDULE_GROUPS_DIR", tmp_path)
    return tmp_path


def _stub_service():
    svc = MagicMock()
    svc.reload = MagicMock(return_value=None)
    svc.known_groups = frozenset({"GRP_A"})
    return svc


@pytest.mark.asyncio
@freeze_time("2026-05-26 09:00:00", tz_offset=3)
async def test_force_refresh_calls_client_and_saves(isolated_data):
    (isolated_data / "GRP_A").mkdir()
    client = AsyncMock()
    client.fetch_week = AsyncMock(return_value=FIXTURE_RAW)

    schedule_service = _stub_service()
    refresher = ScheduleRefresher(
        client=client,
        schedule_service=schedule_service,
        group_ids={"GRP_A": 99000},
        weeks_ahead=3,
        lazy_ttl_min=60,
    )
    result = await refresher.force_refresh("test")
    assert "GRP_A" in result.updated_groups
    schedule_service.reload.assert_called_once()
    assert (isolated_data / "GRP_A" / "schedule.json").exists()


@pytest.mark.asyncio
@freeze_time("2026-05-26 09:00:00", tz_offset=3)
async def test_ensure_fresh_skips_when_within_ttl(isolated_data):
    (isolated_data / "GRP_A").mkdir()
    # Свежий snapshot: freeze_time(tz_offset=3) даёт datetime.now(TZ)=15:00 MSK;
    # сохраняем 14:50 MSK — разница 10 мин < TTL 60 мин → должны пропустить.
    save_schedule("GRP_A", [], fetched_at=datetime(2026, 5, 26, 14, 50, tzinfo=TZ))

    client = AsyncMock()
    schedule_service = _stub_service()
    refresher = ScheduleRefresher(
        client=client, schedule_service=schedule_service,
        group_ids={"GRP_A": 99000}, weeks_ahead=3, lazy_ttl_min=60,
    )
    result = await refresher.ensure_fresh("test")
    assert result.skipped_groups == ["GRP_A"]
    client.fetch_week.assert_not_called()


@pytest.mark.asyncio
@freeze_time("2026-05-26 09:00:00", tz_offset=3)
async def test_ensure_fresh_refreshes_when_ttl_expired(isolated_data):
    (isolated_data / "GRP_A").mkdir()
    save_schedule("GRP_A", [], fetched_at=datetime(2026, 5, 26, 7, 0, tzinfo=TZ))

    client = AsyncMock()
    client.fetch_week = AsyncMock(return_value=FIXTURE_RAW)
    schedule_service = _stub_service()
    refresher = ScheduleRefresher(
        client=client, schedule_service=schedule_service,
        group_ids={"GRP_A": 99000}, weeks_ahead=3, lazy_ttl_min=60,
    )
    result = await refresher.ensure_fresh("test")
    assert "GRP_A" in result.updated_groups
    client.fetch_week.assert_called()


@pytest.mark.asyncio
@freeze_time("2026-05-26 09:00:00", tz_offset=3)
async def test_all_weeks_fail_does_not_overwrite_old_snapshot(isolated_data):
    (isolated_data / "GRP_A").mkdir()
    save_schedule("GRP_A", [], fetched_at=datetime(2026, 5, 25, 9, 0, tzinfo=TZ))

    client = AsyncMock()
    client.fetch_week = AsyncMock(side_effect=ScheduleError("сеть"))
    schedule_service = _stub_service()
    refresher = ScheduleRefresher(
        client=client, schedule_service=schedule_service,
        group_ids={"GRP_A": 99000}, weeks_ahead=3, lazy_ttl_min=60,
    )
    result = await refresher.force_refresh("test")
    assert "GRP_A" in result.failed_groups
    # fetched_at не двинулся
    raw = json.loads((isolated_data / "GRP_A" / "schedule.json").read_text())
    assert raw["fetched_at"].startswith("2026-05-25")


@pytest.mark.asyncio
@freeze_time("2026-05-26 09:00:00", tz_offset=3)
async def test_partial_failure_still_writes_what_we_have(isolated_data):
    (isolated_data / "GRP_A").mkdir()
    client = AsyncMock()
    # 1-я неделя ок, остальные падают
    client.fetch_week = AsyncMock(side_effect=[FIXTURE_RAW, ScheduleError("сеть"), ScheduleError("сеть"), ScheduleError("сеть")])
    schedule_service = _stub_service()
    refresher = ScheduleRefresher(
        client=client, schedule_service=schedule_service,
        group_ids={"GRP_A": 99000}, weeks_ahead=3, lazy_ttl_min=60,
    )
    result = await refresher.force_refresh("test")
    assert "GRP_A" in result.updated_groups
    raw = json.loads((isolated_data / "GRP_A" / "schedule.json").read_text())
    assert len(raw["events"]) >= 1


@pytest.mark.asyncio
@freeze_time("2026-05-26 09:00:00", tz_offset=3)
@pytest.mark.parametrize("failed_week", [0, 1])
async def test_failed_week_keeps_old_events_without_diff(isolated_data, failed_week):
    """Неделя не загрузилась — её прежние пары остаются, в беседу не уходит ложная отмена."""
    weeks = [FIXTURE_RAW, [{**FIXTURE_RAW[0], "__date": "2026-06-07"}], [], []]
    client = AsyncMock()
    refresher = ScheduleRefresher(
        client=client, schedule_service=_stub_service(),
        group_ids={"GRP_A": 99000}, weeks_ahead=3, lazy_ttl_min=60,
    )
    client.fetch_week = AsyncMock(side_effect=weeks)
    await refresher.force_refresh("test")

    partial = list(weeks)
    partial[failed_week] = ScheduleError("сеть")
    client.fetch_week = AsyncMock(side_effect=partial)
    result = await refresher.force_refresh("test")

    raw = json.loads((isolated_data / "GRP_A" / "schedule.json").read_text())
    assert [e["start"][:10] for e in raw["events"]] == ["2026-05-26", "2026-06-07"]
    assert not result.diff_message


@pytest.mark.asyncio
@freeze_time("2026-05-26 09:00:00", tz_offset=3)
async def test_extra_folders_on_disk_are_ignored(isolated_data):
    """Источник правды для списка групп — env (self.group_ids), а не iterdir.
    Лишние подпапки на диске (logs, ручные, чужие группы) refresher не трогает."""
    (isolated_data / "GRP_A").mkdir()
    (isolated_data / "99999").mkdir()   # чужая группа на диске, нет в env
    (isolated_data / "logs").mkdir()    # системная папка (логи бота)
    client = AsyncMock()
    client.fetch_week = AsyncMock(return_value=FIXTURE_RAW)
    schedule_service = _stub_service()
    refresher = ScheduleRefresher(
        client=client, schedule_service=schedule_service,
        group_ids={"GRP_A": 99000},  # только GRP_A в env
        weeks_ahead=3, lazy_ttl_min=60,
    )
    result = await refresher.force_refresh("test")
    assert result.updated_groups == ["GRP_A"]
    for stray in ("99999", "logs"):
        assert stray not in result.updated_groups
        assert stray not in result.skipped_groups
        assert stray not in result.failed_groups


@pytest.mark.asyncio
@freeze_time("2026-05-26 09:00:00", tz_offset=3)
async def test_creates_missing_group_folder_on_first_refresh(isolated_data):
    """На чистой установке подпапки data/<CODE>/ ещё нет. Refresher должен пойти
    в API расписания по коду из env и save_schedule создаст папку + schedule.json сам."""
    assert not (isolated_data / "GRP_A").exists()
    client = AsyncMock()
    client.fetch_week = AsyncMock(return_value=FIXTURE_RAW)
    schedule_service = _stub_service()
    refresher = ScheduleRefresher(
        client=client, schedule_service=schedule_service,
        group_ids={"GRP_A": 99000},
        weeks_ahead=3, lazy_ttl_min=60,
    )
    result = await refresher.force_refresh("test")
    assert result.updated_groups == ["GRP_A"]
    assert (isolated_data / "GRP_A" / "schedule.json").exists()
    client.fetch_week.assert_called()


@pytest.mark.asyncio
@freeze_time("2026-05-26 09:00:00", tz_offset=3)
async def test_empty_group_ids_returns_nothing(isolated_data):
    """Без env-конфига refresher не должен пытаться никого обновлять."""
    (isolated_data / "GRP_A").mkdir()  # даже если папка есть — без env её нет в работе
    client = AsyncMock()
    schedule_service = _stub_service()
    refresher = ScheduleRefresher(
        client=client, schedule_service=schedule_service,
        group_ids={},
        weeks_ahead=3, lazy_ttl_min=60,
    )
    result = await refresher.force_refresh("test")
    assert result.updated_groups == []
    assert result.failed_groups == []
    client.fetch_week.assert_not_called()
