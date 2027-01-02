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


async def test_boot_warms_every_slot_without_waiting_for_visitors(monkeypatch):
    year = datetime.now(timezone.utc).year
    drivers = pd.DataFrame([{"driverId": f"driver{i}", "driverCode": f"D{i}", "points": i} for i in range(9)])
    teams = pd.DataFrame([{"constructorId": f"team{i}", "points": i} for i in range(6)])
    events = [{"round": i, "race_start_utc": f"2020-03-{i:02}T00:00:00Z"} for i in range(1, 10)]
    monkeypatch.setattr(stats.data, "get_driver_standings_async", AsyncMock(return_value=drivers))
    monkeypatch.setattr(stats.data, "get_constructor_standings_async", AsyncMock(return_value=teams))
    monkeypatch.setattr(stats.data, "get_season_schedule_short_async", AsyncMock(return_value=events))
    monkeypatch.setattr(stats.data, "get_race_results_async", AsyncMock(return_value=race()))
    monkeypatch.setattr(stats.data, "get_driver_details_async", AsyncMock(side_effect=lambda did, y, code: {
        "driverId": did, "season": y, "season_stats": {"points": int(did[-1])}}))
    monkeypatch.setattr(stats.data, "get_constructor_details_async", AsyncMock(side_effect=lambda cid, y: {
        "constructorId": cid, "season": y, "season_stats": {"points": int(cid[-1])}}))
    monkeypatch.setattr(standings_history, "load_history_year", AsyncMock(return_value=[{"id": "test", "round": 9}]))
    await stats.refresh()
    for season in (year, year - 1):
        assert len(await stats.read_rounds(season, range(1, 10), False)) == 9
        assert (await stats.read(season, "drivers", 3))["driverId"].tolist() == drivers["driverId"].tolist()
        assert (await stats.read(season, "constructor", "team5"))["season_stats"]["points"] == 5
        assert (await stats.read(season, "driver", "driver8"))["season_stats"]["points"] == 8
    assert await stats.read(year - 9, "history-constructors")
    assert stats.data.get_driver_details_async.await_count == 18


async def test_first_open_while_profile_is_in_flight(monkeypatch):
    year = datetime.now(timezone.utc).year
    started, release = asyncio.Event(), asyncio.Event()
    frame = pd.DataFrame([{"driverId": "norris", "driverCode": "NOR", "position": 3, "points": 137}])
    stats._write(stats._key(year, "drivers", ""), frame, None)
    teams = pd.DataFrame([{"constructorId": "mercedes", "constructorName": "Mercedes", "position": 1, "points": 320}])
    stats._write(stats._key(year, "constructors", ""), teams, None)
    cold = AsyncMock(side_effect=AssertionError("request must not wait on a provider"))
    monkeypatch.setattr(api, "get_driver_details_async", cold)
    monkeypatch.setattr(api, "get_constructor_details_async", cold)

    async def biography():
        started.set()
        await release.wait()
        return {"driverId": "norris", "season": year, "season_stats": {"points": 137}, "bio": "Ready"}

    entry = stats.Entry(year, "driver", "norris", biography, stats.HOUR)
    task = asyncio.create_task(stats._refresh([entry]))
    await started.wait()
    try:
        basic = await asyncio.wait_for(api.api_driver_details("NOR", None, year), timeout=1)
        assert basic["pending_details"] and basic["season_stats"] == {"points": 137, "position": 3}
        team = await api.api_constructor_details("mercedes", year)
        assert team["pending_details"] and team["season_stats"] == {"points": 320, "position": 1}
        assert await stats.roster_profile(year, "driver", "unrelated", "NOR") is None
    finally:
        release.set()
        await task
    assert (await api.api_driver_details("NOR", None, year))["bio"] == "Ready"
    cold.assert_not_awaited()


async def test_partial_graph_and_latest_do_not_refetch_missing_rounds(monkeypatch):
    year = 2024
    schedule = [{"round": i, "race_start_utc": f"2024-01-0{i}T12:00:00Z",
                 "quali_start_utc": f"2024-01-0{i}T09:00:00Z"} for i in (1, 2)]
    monkeypatch.setattr(stats.published_calendar, "PUBLISHED", ())
    stats._write(stats._key(year, "schedule", ""), schedule, None)
    stats._write(stats._key(year, "race", 1), race(), None)
    rows = [{"driver": code, "position": p} for p, code in enumerate(race()["Abbreviation"], 1)]
    stats._write(stats._key(year, "quali", 1), (1, rows), None)
    stats._write(stats._key(year, "drivers", ""), pd.DataFrame([{"driverCode":"RUS", "points":25}]), None)
    cold = AsyncMock(side_effect=AssertionError("cold stage blocked a prepared response"))
    for name in ("get_race_results_async", "get_quali_for_round_async", "_get_latest_quali_async"):
        monkeypatch.setattr(api, name, cold)
    result = await api._build_driver_comparison(["RUS"], year)
    assert result["series"][0]["history"] == [25, None] and result["data_incomplete"]
    assert (await api.api_race_results(None, year, None))["round"] == 1
    assert (await api.api_quali_results(None, year, None))["round"] == 1
    cold.assert_not_awaited()
    assert stats._archive_marker(year, "requested").exists()


async def test_aged_confirmed_entry_stays_until_valid_replacement(monkeypatch):
    entry = stats.Entry(2025, "race", 4, AsyncMock(return_value=race().iloc[:8]), stats.DAY)
    stats._write(entry.key, race(), None, 3 * stats.DAY)
    await stats._refresh([entry])
    real_now = stats.time.time()
    monkeypatch.setattr(stats.time, "time", lambda: real_now + 100 * stats.DAY)
    await stats._refresh([entry])
    assert len(await stats.read(2025, "race", 4)) == 10
    entry.source.assert_awaited_once()
    stats._path(entry.key).write_bytes(b"corrupt")
    assert await stats.read(2025, "race", 4) is None


async def test_archive_sweep_prioritizes_demand_and_respects_cooldown(monkeypatch):
    year = datetime.now(timezone.utc).year
    await stats.request_season(1997)
    await stats.request_season(1949)
    assert stats._next_archive(year) == 1997
    monkeypatch.setattr(stats.source_budget, "cooldowns", lambda _: {"api.jolpi.ca": "later"})
    called = AsyncMock(return_value=pd.DataFrame())
    monkeypatch.setattr(stats.data, "get_driver_standings_async", called)
    await stats.refresh_archive()
    called.assert_not_awaited()
    assert stats._next_archive(year) == 1997
    monkeypatch.setattr(stats.source_budget, "cooldowns", lambda _: {})
    monkeypatch.setattr(stats.data, "get_constructor_standings_async", AsyncMock(return_value=pd.DataFrame()))
    monkeypatch.setattr(stats.data, "get_season_schedule_short_async", AsyncMock(return_value=[]))
    monkeypatch.setattr(standings_history, "load_history_year", AsyncMock(return_value=[{"id": "driver", "round": 1}]))
    await stats.refresh_archive()
    called.assert_awaited_once_with(1997, None)
    assert await stats.read(1950, "history-drivers")
    assert not await stats.read(1957, "history-constructors")
    assert await stats.read(1958, "history-constructors")
    assert stats._next_archive(year) == year - 2


async def test_last_years_finale_is_visible_during_first_unpublished_results(monkeypatch):
    year = datetime.now(timezone.utc).year
    event = {"round": 1, "event_name": "New", "race_start_utc": "2024-03-01T10:00:00Z"}
    last = dict(event, round=22, event_name="Finale")
    schedules = AsyncMock(side_effect=[[event], [last]])
    monkeypatch.setattr(api, "get_season_schedule_short_async", schedules)
    stats._write(stats._key(year - 1, "race", 22), race(), None)
    cold = AsyncMock(side_effect=AssertionError("waiting for new results"))
    monkeypatch.setattr(api, "get_race_results_async", cold)
    result = await api.api_latest_result()
    assert result["season"] == year - 1 and result["round"] == 22
    cold.assert_not_awaited()


async def test_empty_current_roster_does_not_replace_last_available_table(monkeypatch):
    year = datetime.now(timezone.utc).year
    item = stats.Entry(year, "drivers", "", AsyncMock(return_value=pd.DataFrame()), 1)
    await stats._refresh([item])
    blocked = AsyncMock(side_effect=AssertionError("worker already checked preseason"))
    monkeypatch.setattr(api, "get_driver_standings_async", blocked)
    assert (await api._public_standings("drivers", year)).empty
    table = pd.DataFrame([{"driverId": "norris", "driverCode": "NOR", "points": 25}])
    stats._write(item.key, table, None)
    assert (await api._public_standings("drivers", year))["points"].tolist() == [25]
    blocked.assert_not_awaited()


async def test_newer_saved_qualifying_is_not_overwritten_by_older_publication(monkeypatch):
    year = 2024
    schedule = [{"round": i, "quali_start_utc": f"2024-01-0{i}T12:00:00Z"} for i in (1, 2)]
    monkeypatch.setattr(stats.published_calendar, "PUBLISHED", ())
    stats._write(stats._key(year, "schedule", ""), schedule, None)
    positions = [{"position": p, "driver": code, "best": "1:30.0"}
                 for p, code in enumerate(race()["Abbreviation"], 1)]
    stats._write(stats._key(year, "quali", 1), (1, positions), None)
    saved = {"season": year, "round": 2, "results": positions}
    monkeypatch.setattr(api, "get_cached_quali_results", AsyncMock(return_value=saved))
    overwrite = AsyncMock(side_effect=AssertionError("must not regress the saved round"))
    monkeypatch.setattr(api, "set_cached_quali_results", overwrite)
    monkeypatch.setattr(api, "get_favorites_for_user_id", AsyncMock(return_value=({"RUS"}, set())))
    result = await api.api_quali_results(31, year, None)
    assert result["round"] == 2 and result["results"][0]["is_favorite_driver"]
    assert "is_favorite_driver" not in saved["results"][0]
    overwrite.assert_not_awaited()


async def test_archive_rotates_even_when_a_slow_year_does_not_finish(monkeypatch):
    year = datetime.now(timezone.utc).year
    await stats.request_season(2001)
    assert stats._next_archive(year) == 2001
    monkeypatch.setattr(stats, "_refresh", AsyncMock(return_value=False))
    await stats.refresh_archive()
    assert stats._next_archive(year) == year - 2
