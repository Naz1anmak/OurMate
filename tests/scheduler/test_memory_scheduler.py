"""Ночной запуск анализа: время, догон после простоя, сбои."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import src.bot.scheduler.memory_scheduler as ms
from src.bot.services.memory.store import RawMessage

DAY = 86400


@pytest.fixture
def parts(monkeypatch):
    notify = AsyncMock()
    monkeypatch.setattr(ms, "notify_owner_error", notify)
    monkeypatch.setattr(ms, "get_cached_bot_identity",
                        AsyncMock(return_value=(SimpleNamespace(full_name="Бот Ботович"), "@b")))
    monkeypatch.setattr(ms, "MEMORY_ANALYZE_HOUR", 3)
    monkeypatch.setattr(ms, "MEMORY_ANALYZE_MINUTE", 30)
    monkeypatch.setattr(ms, "MEMORY_EXCLUDE_IDS", frozenset({99}))
    store = AsyncMock()
    store.pending.return_value = []
    analyzer = SimpleNamespace(run=AsyncMock(return_value=1), bot_name=None)
    return ms.MemoryScheduler(object(), analyzer, store), analyzer, store, notify


def old(age):
    import time
    return [RawMessage(1, int(time.time()) - age, 1, "А", "т")]


async def test_job_time(parts):
    scheduler, _, store, _ = parts
    await scheduler.start()
    try:
        job = scheduler.scheduler.get_jobs()[0]
        assert (job.next_run_time.hour, job.next_run_time.minute) == (3, 30)
        store.init.assert_awaited_once()
        store.forget_people.assert_awaited_once_with(frozenset({99}))
    finally:
        scheduler.stop()


@pytest.mark.parametrize(("age", "runs"), [(2 * DAY, 1), (3600, 0)])
async def test_catch_up_after_downtime(parts, age, runs):
    scheduler, analyzer, store, _ = parts
    store.pending.return_value = old(age)
    await scheduler.start()
    await asyncio.sleep(0.01)
    scheduler.stop()
    assert analyzer.run.await_count == runs


async def test_failure_is_reported_and_cleanup_still_runs(parts):
    scheduler, analyzer, store, notify = parts
    analyzer.run.side_effect = RuntimeError("нет сети")
    await scheduler.run_once()
    notify.assert_awaited_once()
    store.cleanup.assert_awaited_once()


async def test_bot_name_is_passed(parts):
    scheduler, analyzer, _, _ = parts
    await scheduler.run_once()
    assert analyzer.bot_name == "Бот Ботович"


async def test_no_parallel_runs(parts):
    scheduler, analyzer, _, _ = parts
    active, peak = 0, 0

    async def slow():
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return 1
    analyzer.run = slow
    await asyncio.gather(scheduler.run_once(), scheduler.run_once())
    assert peak == 1


async def test_cleanup_failure_is_reported(parts):
    scheduler, _, store, notify = parts
    store.cleanup.side_effect = OSError("readonly")
    await scheduler.run_once()
    notify.assert_awaited_once()


async def test_broken_store_does_not_stop_the_bot(parts, monkeypatch):
    _, _, store, notify = parts
    store.init.side_effect = OSError("readonly")
    monkeypatch.setattr(ms, "MEMORY_ENABLED", True)
    monkeypatch.setattr(ms, "memory_store", store)
    assert await ms.start_memory_scheduler(object()) is None
    notify.assert_awaited_once()
