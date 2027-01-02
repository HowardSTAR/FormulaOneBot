"""Public weekend views share the worker's archive without a synchronous FastF1 read."""
import threading
from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest

from app.api import miniapp_api as api

pytestmark = pytest.mark.asyncio


async def test_archive_supplies_details_sessions_and_next_timer(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2024, 3, 8, tzinfo=tz)

    monkeypatch.setattr(api, "datetime", Clock)
    event = {
        "round": 2, "event_name": "Archived GP", "location": "Sakhir",
        "race_start_utc": "2024-03-10T12:00:00Z",
        "sprint_start_utc": "2024-03-09T14:00:00Z",
        "quali_start_utc": "2024-03-09T16:00:00Z",
        "practice1_start_utc": "2024-03-08T10:00:00Z", "practice1_status": "cancelled",
        "sprint_quali_start_utc": "2024-03-08T13:00:00Z",
    }
    cache = AsyncMock(return_value=[{"round": 1}, event])
    monkeypatch.setattr(api.public_stats, "read", cache)
    monkeypatch.setattr(api, "build_next_race_payload", AsyncMock(return_value={
        "status": "ok", "season": 2024, "round": 2,
    }))
    cold = Mock(side_effect=AssertionError("archive hit contacted FastF1"))
    monkeypatch.setattr(api, "get_weekend_schedule", cold)
    monkeypatch.setattr(api, "get_event_details_async", cold)
    monkeypatch.setattr(api, "get_season_schedule_short_async", cold)

    details = await api.api_race_details(2024, 2)
    assert details["location"] == "Sakhir"
    assert [s["name"] for s in details["sessions"]] == [
        "Спринт-квалификация", "Спринт", "Квалификация", "Гонка",
    ]
    assert (await api.api_weekend_schedule(2024, 2))["sessions"] == details["sessions"]
    timer = await api.api_next_race(2024, None)
    assert timer["next_session_name"] == "Спринт-квалификация"
    assert timer["next_session_iso"] == "2024-03-08T13:00:00Z"
    cold.assert_not_called()
    cache.assert_awaited_with(2024, "schedule")


async def test_reviewed_schedule_has_priority_over_unrelated_archive(monkeypatch):
    archive = AsyncMock(side_effect=AssertionError("must read the reviewed calendar directly"))
    monkeypatch.setattr(api.public_stats, "read", archive)
    weekend = await api.api_weekend_schedule(2027, 1)
    assert weekend["sessions"] == (await api.api_race_details(2027, 1))["sessions"]
    assert weekend["sessions"][0]["utc_iso"] == "2027-03-12T11:30:00+00:00"
    archive.assert_not_awaited()


async def test_cancelled_archive_does_not_restore_stale_sessions(monkeypatch):
    event = {"round": 1, "is_cancelled": True, "race_start_utc": "2024-03-10T12:00:00Z"}
    monkeypatch.setattr(api.public_stats, "read", AsyncMock(return_value=[event]))
    monkeypatch.setattr(api, "get_weekend_schedule", Mock(side_effect=AssertionError("cancelled")))
    assert (await api.api_weekend_schedule(2024, 1))["sessions"] == []


async def test_cold_missing_details_uses_provider_off_event_loop(monkeypatch):
    main_thread = threading.get_ident()

    def sessions(season, number):
        assert threading.get_ident() != main_thread
        assert (season, number) == (2024, 2)
        return [{"name": "Race", "utc_iso": "2024-03-10T12:00:00Z"}]

    monkeypatch.setattr(api.public_stats, "read", AsyncMock(return_value=None))
    priority = AsyncMock()
    monkeypatch.setattr(api.public_stats, "request_season", priority)
    monkeypatch.setattr(api, "get_event_details_async", AsyncMock(return_value=None))
    monkeypatch.setattr(api, "get_season_schedule_short_async", AsyncMock(return_value=[{"round": 2}]))
    monkeypatch.setattr(api, "get_weekend_schedule", sessions)
    assert (await api.api_race_details(2024, 2))["sessions"][0]["name"] == "Гонка"
    priority.assert_awaited_with(2024)


async def test_native_archived_weekend_uses_worker_snapshot(monkeypatch):
    from app.api import weekend_api
    from app.services import race_schedule
    event = {"round": 1, "event_name": "Archived GP", "country": "Bahrain", "location": "Sakhir",
             "date": "2024-03-10", "race_start_utc": "2024-03-10T12:00:00Z",
             "practice1_start_utc": "2024-03-08T11:00:00Z"}
    api.public_stats._write(api.public_stats._key(2024, "schedule", ""), [event], None)
    cold = AsyncMock(side_effect=AssertionError("archive hit contacted FastF1"))
    monkeypatch.setattr(weekend_api, "get_weekend_schedule", cold)
    monkeypatch.setattr(weekend_api, "get_season_schedule_short_async", cold)
    monkeypatch.setattr(race_schedule, "get_season_schedule_short_async", cold)
    result = await weekend_api.get_weekend(2024, 1)
    assert [s.code for s in result.sessions] == ["practice_1", "race"]
    assert (await weekend_api.get_weekend(2024, None)).status == "season_finished"
    cold.assert_not_called()


async def test_schedule_preserves_known_times_unless_withdrawn():
    from app.services import public_stats
    entry = public_stats.Entry(2025, "schedule", "", AsyncMock(), 60)
    old = [{"round": 1, "race_start_utc": "2025-03-10T12:00:00Z"}]
    assert not entry.valid([{"round": 1}], old)
    assert entry.valid([{"round": 1, "is_cancelled": True}], old)
    assert entry.valid([{"round": 1, "race_status": "postponed"}], old)
