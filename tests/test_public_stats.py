"""Offline drills for the snapshots shared by the worker and both web processes."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from app.api import miniapp_api as api
from app.services import public_stats as stats, standings_history, pirelli_motorsport

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def reset_backoff(monkeypatch):
    monkeypatch.setattr(stats, "_retry_after", {})


def race():
    return pd.DataFrame([
        {"Position": n, "Abbreviation": code, "Points": 25 if n == 1 else 0,
         "TeamName": "Mercedes" if n == 1 else "Other", "DataComplete": True}
        for n, code in enumerate(("RUS", "NOR", "VER", "LEC", "PIA", "HAD", "ALO", "HAM", "ALB", "SAI"), 1)
    ])


async def test_worker_prepares_profiles_results_comparisons_and_history_once(monkeypatch):
    year = datetime.now(timezone.utc).year
    drivers = pd.DataFrame([{"driverId": "russell", "driverCode": "RUS", "points": 25, "position": 1}])
    teams = pd.DataFrame([{"constructorId": "mercedes", "constructorName": "Mercedes", "points": 25, "position": 1}])
    drivers.attrs["round"] = teams.attrs["round"] = 1
    schedule = [{"round": 1, "event_name": "Test GP", "race_start_utc": "2021-01-03T13:00:00Z",
                 "quali_start_utc": "2021-01-02T13:00:00Z"}]
    qualifying = [{"position": p, "driver": code} for p, code in enumerate(race()["Abbreviation"], 1)]
    providers = {
        "get_driver_standings_async": AsyncMock(return_value=drivers),
        "get_constructor_standings_async": AsyncMock(return_value=teams),
        "get_driver_details_async": AsyncMock(side_effect=lambda did, y, code: {
            "driverId": did, "code": code, "season": y, "season_stats": {"points": 25}}),
        "get_constructor_details_async": AsyncMock(side_effect=lambda cid, y: {
            "constructorId": cid, "season": y, "season_stats": {"points": 25}}),
        "get_race_results_async": AsyncMock(return_value=race()),
        "get_quali_for_round_async": AsyncMock(return_value=(1, qualifying)),
    }
    for name, loader in providers.items():
        monkeypatch.setattr(stats.data, name, loader)
        monkeypatch.setattr(api, name, AsyncMock(side_effect=AssertionError("HTTP contacted source")))
    monkeypatch.setattr(standings_history, "load_history_year", AsyncMock(return_value=[
        {"id": "russell", "position": 1, "name": "George Russell", "round": 1},
    ]))
    monkeypatch.setattr(stats.data, "get_season_schedule_short_async", AsyncMock(return_value=schedule))
    monkeypatch.setattr(api, "get_season_schedule_short_async", AsyncMock(return_value=schedule))
    await stats.refresh()
    await stats.refresh()
    assert all(loader.await_count == 2 for loader in providers.values())  # Once per season.
    monkeypatch.setattr(standings_history, "load_history_year", AsyncMock(side_effect=AssertionError("cold")))
    assert (await api.api_driver_details("RUS", None, year))["driverId"] == "russell"
    assert (await api.api_driver_details("RUS", "63", year))["season"] == year
    assert (await api.api_constructor_details("mercedes", year))["season_stats"]["points"] == 25
    assert (await api.api_drivers(year, None, None))["drivers"][0]["is_favorite"] is False
    monkeypatch.setattr(api, "get_favorites_for_user_id", AsyncMock(return_value=({"RUS"}, set())))
    assert (await api.api_drivers(year, None, 15))["drivers"][0]["is_favorite"] is True
    assert (await api.api_drivers(year, None, None))["drivers"][0]["is_favorite"] is False
    result = await api._build_driver_comparison(["RUS"], year)
    assert result["series"][0]["history"] == [25]
    assert result["series"][0]["quali_wins"] == 1
    assert (await api._build_team_comparison(["Mercedes"], year))["series"][0]["history"] == [25]
    assert (await api.api_latest_result())["top"] == ["RUS", "NOR", "VER"]
    history = await standings_history.get_standings_history("drivers", ["russell"], year - 1, year)
    assert [row["status"] for row in history["years"]] == ["available", "available"]
    for name in providers:
        getattr(api, name).assert_not_awaited()


async def test_refresh_is_atomic_and_poor_source_preserves_previous(monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()

    async def source():
        started.set()
        await release.wait()
        return {**old, "career_stats": {"available": False}}

    entry = stats.Entry(2025, "driver", "russell", source, 0)
    old = {"driverId": "russell", "season": 2025, "season_stats": {"grand_prix_races": 10},
           "career_stats": {"available": True}}
    stats._write(entry.key, old, None, stats.DAY)
    task = asyncio.create_task(stats._refresh([entry], 1))
    await started.wait()
    assert await stats.read(2025, "driver", "russell") == old
    release.set()
    await task
    assert await stats.read(2025, "driver", "russell") == old
    assert await stats.read(2026, "driver", "russell") is None
    assert await stats.read(2025, "driver", "../russell") is None


async def test_backoff_allows_next_profile_and_incomplete_race_never_replaces_result():
    failed = stats.Entry(2025, "race", 1, AsyncMock(side_effect=TimeoutError), 0)
    pending = stats.Entry(2025, "race", 2, AsyncMock(return_value=race().assign(DataComplete=False)), 0)
    fresh = stats.Entry(2025, "race", 3, AsyncMock(return_value=race()), stats.HOUR)
    stats._write(pending.key, race(), None, stats.DAY)
    for _ in range(3):
        await stats._refresh([failed, pending, fresh], 2)
    assert (await stats.read(2025, "race", 2))["DataComplete"].all()
    assert (await stats.read(2025, "race", 3))["DataComplete"].all()
    assert all(entry.source.await_count == 1 for entry in (failed, pending, fresh))


async def test_calendar_skips_unfinished_cancelled_and_testing():
    now = datetime.now(timezone.utc)
    past = (now - timedelta(days=2)).isoformat()
    event = {"round": 1, "race_start_utc": past, "qualifying_status": "cancelled",
             "quali_start_utc": past, "practice1_start_utc": past,
             "sprint_start_utc": (now + timedelta(days=1)).isoformat()}
    events = [event, dict(event, round=2, is_testing=True), dict(event, round=3, is_cancelled=True)]
    assert [(s.kind, s.identifier) for s in stats._sessions(2026, events, now)] == [("race", 1), ("practice1", 1)]


async def test_published_calendar_wins_over_stale_file_and_circuit_uses_archived_schedule(monkeypatch):
    old = [{"round": 1, "event_name": "Old"}]
    for year in (2024, 2027):
        stats._write(stats._key(year, "schedule", ""), old, None, stats.DAY)
    monkeypatch.setattr(stats.published_calendar, "PUBLISHED", (2027,))
    loader = AsyncMock(return_value=[{"round": 1, "is_cancelled": True}])
    assert (await stats.schedule_for_display(2027, loader))[0]["is_cancelled"] is True
    loader.assert_awaited_once_with(2027)
    offline = AsyncMock(side_effect=AssertionError("unnecessary calendar download"))
    monkeypatch.setattr(stats.data, "get_season_schedule_short_async", offline)
    assert (await pirelli_motorsport.get_profile(2024, 1))["status"] == "unavailable"
    offline.assert_not_awaited()


async def test_latest_finished_classification_is_immediate_during_live_session(monkeypatch):
    now = datetime.now(timezone.utc)
    events = [{"round": 1, "event_name": "Test GP", "race_start_utc": (now - timedelta(minutes=5)).isoformat(),
               "quali_start_utc": (now - timedelta(days=1)).isoformat()}]
    monkeypatch.setattr(api, "get_season_schedule_short_async", AsyncMock(return_value=events))
    upstream = AsyncMock(side_effect=AssertionError("live session queried synchronously"))
    monkeypatch.setattr(api, "get_race_results_async", upstream)
    rows = [{"driver": code, "position": i} for i, code in enumerate(race()["Abbreviation"], 1)]
    stats._write(stats._key(now.year, "quali", 1), (1, rows), None, stats.DAY)
    assert (await api.api_latest_result())["session"] == "quali"
    upstream.assert_not_awaited()


async def test_invalid_or_expired_publication_uses_filtered_provider(monkeypatch):
    key = stats._key(2024, "constructors", "")
    stats._write(key, "old", None, -1)
    assert await stats.read(2024, "constructors") is None
    stats._path(key).write_bytes(b"bad")
    loader = AsyncMock(return_value=pd.DataFrame())
    monkeypatch.setattr(api, "get_constructor_standings_async", loader)
    assert (await api._public_standings("constructors", 2024)).empty
    stats._write(key, "latest", None, stats.HOUR)
    assert (await api._public_standings("constructors", 2024, 2)).empty
    assert loader.await_count == 2
