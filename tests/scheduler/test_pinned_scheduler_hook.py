from unittest.mock import AsyncMock, MagicMock
import pytest

from src.bot.scheduler.pinned_schedule_scheduler import PinnedScheduleScheduler


@pytest.mark.asyncio
async def test_pinned_cron_job_refresh_then_diff_then_render():
    bot = AsyncMock()
    sched = PinnedScheduleScheduler(bot)
    refresher = AsyncMock()
    refresher.force_refresh = AsyncMock(return_value=MagicMock(diff_message="🗓️ ..."))
    sched.refresher = refresher
    sched._update_pinned_message = AsyncMock()

    await sched._cron_job()
    refresher.force_refresh.assert_called_once_with("cron:pinned")
    bot.send_message.assert_called_once()
    sched._update_pinned_message.assert_called_once()


@pytest.mark.asyncio
async def test_update_now_calls_update_pinned_without_refresh():
    bot = AsyncMock()
    sched = PinnedScheduleScheduler(bot)
    refresher = AsyncMock()
    sched.refresher = refresher
    sched._update_pinned_message = AsyncMock()

    await sched.update_now()
    sched._update_pinned_message.assert_called_once()
    refresher.force_refresh.assert_not_called()


@pytest.mark.parametrize("enabled, hours, asks_portal", [
    (True, [11, 15, 17], False),   # портал проверяется днём, ночью только перерисовка
    (True, [], True),              # других проверок нет — остаётся эта
    (False, [11], True),
])
def test_scheduled_pin_update_skips_portal_when_checked_by_day(monkeypatch, enabled, hours, asks_portal):
    import src.bot.scheduler.pinned_schedule_scheduler as ps
    monkeypatch.setattr(ps, "SCHEDULE_AUTO_UPDATE_ENABLED", enabled)
    monkeypatch.setattr(ps, "SCHEDULE_AUTO_REFRESH_HOURS", hours)
    monkeypatch.setattr(ps, "PINNED_SCHEDULE_ENABLED", True)
    monkeypatch.setattr(ps.asyncio, "create_task", lambda coro: coro.close())
    sched = PinnedScheduleScheduler(AsyncMock())
    sched.scheduler = MagicMock()
    sched.start()
    job = sched.scheduler.add_job.call_args.args[0]
    assert job == (sched._cron_job if asks_portal else sched.update_now)
