import json
from datetime import date
from pathlib import Path

import pytest
from aioresponses import aioresponses

from src.bot.services.schedule_client import DEFAULT_USER_AGENT, ScheduleClient, ScheduleError

FIXTURE = json.loads((Path(__file__).parent.parent / "fixtures" / "schedule_week_sample.json").read_text())


@pytest.mark.asyncio
async def test_fetch_week_returns_flat_list_of_lessons_with_day_date():
    client = ScheduleClient(base_url="https://schedule.example", faculty_id=125, timeout=5)
    with aioresponses() as m:
        m.get("https://schedule.example/api/v1/ruz/scheduler/99000?date=2026-05-25", payload=FIXTURE)
        lessons = await client.fetch_week(99000, date(2026, 5, 25))
    assert len(lessons) == 2
    assert lessons[0]["subject"] == "Subject A"
    assert lessons[0]["__date"] == "2026-05-26"  # подмешиваем day.date


@pytest.mark.asyncio
async def test_fetch_week_raises_on_500():
    client = ScheduleClient(base_url="https://schedule.example", faculty_id=125, timeout=5)
    with aioresponses() as m:
        # Один retry → нужны два ответа
        m.get("https://schedule.example/api/v1/ruz/scheduler/99000?date=2026-05-25", status=500)
        m.get("https://schedule.example/api/v1/ruz/scheduler/99000?date=2026-05-25", status=500)
        with pytest.raises(ScheduleError):
            await client.fetch_week(99000, date(2026, 5, 25))


@pytest.mark.asyncio
async def test_fetch_week_retries_once_on_500_then_succeeds():
    client = ScheduleClient(base_url="https://schedule.example", faculty_id=125, timeout=5)
    with aioresponses() as m:
        m.get("https://schedule.example/api/v1/ruz/scheduler/99000?date=2026-05-25", status=500)
        m.get("https://schedule.example/api/v1/ruz/scheduler/99000?date=2026-05-25", payload=FIXTURE)
        lessons = await client.fetch_week(99000, date(2026, 5, 25))
    assert len(lessons) == 2


def test_public_url_format():
    client = ScheduleClient(base_url="https://schedule.example", faculty_id=125, timeout=5)
    url = client.public_url(99000, date(2026, 5, 25))
    # Без zero-padding в дате, как в реальном API
    assert url == "https://schedule.example/faculty/125/groups/99000?date=2026-5-25"


@pytest.mark.asyncio
async def test_fetch_week_sends_named_user_agent():
    """Запрос уходит с браузерным UA, а не с дефолтным aiohttp."""
    client = ScheduleClient(base_url="https://schedule.example", faculty_id=125, timeout=5)
    with aioresponses() as m:
        m.get("https://schedule.example/api/v1/ruz/scheduler/99000?date=2026-05-25", payload=FIXTURE)
        await client.fetch_week(99000, date(2026, 5, 25))
        headers = next(iter(m.requests.values()))[0].kwargs["headers"]
    assert headers["User-Agent"] == DEFAULT_USER_AGENT
    assert "Mozilla/5.0" in headers["User-Agent"]
    assert "aiohttp" not in headers["User-Agent"]
    assert headers["Accept"].startswith("application/json")


@pytest.mark.asyncio
async def test_portal_error_inside_ok_answer_is_a_failure():
    """Портал сообщает о сбое с кодом 200: принять это за пустую неделю — объявить все пары отменёнными."""
    client = ScheduleClient(base_url="https://schedule.example", faculty_id=125, timeout=5)
    with aioresponses() as m:
        m.get("https://schedule.example/api/v1/ruz/scheduler/99000?date=2026-05-25",
              payload={"error": True, "text": "Ошибка получения данных"}, repeat=True)
        with pytest.raises(ScheduleError, match="Ошибка получения данных"):
            await client.fetch_week(99000, date(2026, 5, 25))


@pytest.mark.asyncio
async def test_week_without_lessons_is_not_a_failure():
    client = ScheduleClient(base_url="https://schedule.example", faculty_id=125, timeout=5)
    with aioresponses() as m:
        m.get("https://schedule.example/api/v1/ruz/scheduler/99000?date=2026-05-25", payload={"days": []})
        assert await client.fetch_week(99000, date(2026, 5, 25)) == []
