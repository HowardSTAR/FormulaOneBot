"""Season handover, reviewed UTC timetable and durable worker updates."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from app.services import published_calendar as calendar, race_schedule
from app.services.schedule_changes import observe
from app.services.session_alerts import upcoming_sessions

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def source():
    return [dict(year=2027, meeting_key=e["meeting_key"], session_name=name, date_start=start, is_cancelled=False)
            for e in calendar.official(2027)["events"] for name, start in e["sessions"].items()]


def client(rows, error=None):
    http = MagicMock()
    response = http.get.return_value.__aenter__.return_value
    response.json = AsyncMock(return_value=rows)
    response.raise_for_status = MagicMock(side_effect=error)
    return http


def test_fia_utc_and_format():
    from zoneinfo import ZoneInfo
    events = calendar.races(calendar.official(2027))
    assert [r["round"] for r in events] == list(range(1, 25))
    assert [r["round"] for r in events if r["is_sprint_weekend"]] == [1, 3, 4, 7, 8, 10, 14, 21, 23, 24]
    assert len(list(upcoming_sessions(events, NOW))) == 120
    assert events[0]["practice1_start_utc"] == "2027-03-12T11:30:00+00:00"
    assert events[4]["available_practice_sessions"] == [1, 2, 3]
    assert events[4]["sprint_start_utc"] is None
    vegas = datetime.fromisoformat(events[21]["race_start_utc"])
    assert vegas.astimezone(ZoneInfo("America/Los_Angeles")).isoformat() == "2027-11-20T20:00:00-08:00"
    assert vegas.astimezone(ZoneInfo("Europe/Moscow")).isoformat() == "2027-11-21T07:00:00+03:00"
    assert events[2]["quali_start_utc"] == "2027-04-03T05:00:00+00:00"
    assert events[2]["race_start_utc"] == "2027-04-04T05:00:00+00:00"


@pytest.mark.asyncio
async def test_handover_keeps_final_standings(api_client, monkeypatch):
    from app.api import miniapp_api
    from app.f1_data import get_season_schedule_short_async
    from app.services import prediction_service

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    async def schedule(year):
        if year == 2026:
            return [dict(round=23, race_start_utc="2026-12-06T13:00:00Z")]
        return await get_season_schedule_short_async(year)

    monkeypatch.setattr(miniapp_api, "datetime", Clock)
    monkeypatch.setattr(race_schedule, "datetime", Clock)
    assert (await api_client.get("/api/seasons")).json() == {"current": 2026, "latest": 2027}
    monkeypatch.setattr(race_schedule, "get_season_schedule_short_async", schedule)
    monkeypatch.setattr(prediction_service, "get_season_schedule_short_async", schedule)
    home = (await api_client.get("/api/next-race")).json()
    assert (home["season"], home["round"], home["standings_season"]) == (2027, 1, 2026)
    assert (await prediction_service.get_prediction_context(NOW))["season"] == 2027
    season = (await api_client.get("/api/season?season=2027")).json()
    assert len(season["races"]) == 24
    for url in ("/api/weekend-schedule?season=2027&round_number=1", "/api/race-details?season=2027&round=1"):
        items = (await api_client.get(url)).json()["sessions"]
        assert [s["name"] for s in items] == ["Практика 1", "Спринт-квалификация", "Спринт", "Квалификация", "Гонка"]
        assert items[-1]["utc_iso"] == home["race_start_utc"]
    shanghai = (await api_client.get("/api/weekend-schedule?season=2027&round_number=5")).json()
    assert [s["name"] for s in shanghai["sessions"]] == [
        "Практика 1", "Практика 2", "Практика 3", "Квалификация", "Гонка",
    ]
    vegas = await api_client.get("/api/calendar/weekend.ics?season=2027&round=22")
    assert vegas.text.count("DTSTART:") == 5
    assert "DTSTART:20271121T040000Z" in vegas.text


@pytest.mark.asyncio
async def test_sync_preserves_last_good_and_revises_reminders(api_client, monkeypatch, tmp_path):
    path = tmp_path / "calendar.json"
    monkeypatch.setattr(calendar, "snapshot_path", lambda year: path)
    rows = source()
    rows[0]["date_start"] = "2027-03-12T12:00:00Z"
    rows[1]["is_cancelled"] = True
    rows[1]["date_start"] = None
    rows[10]["date_start"] = "2027-04-02T02:30:00Z"
    rows.append(dict(session_name="Day 1"))
    for _ in range(2):
        assert await calendar.sync_year(client(rows[::-1]), 2027, NOW)
    snapshot = path.read_bytes()
    for bad in (client([{**rows[0], "date_start": None}, *rows[1:]]), client([]), client(rows[:-2]), client(rows + rows[:1]),
                client(None, aiohttp.ClientResponseError(None, (), status=429)), client(None, TimeoutError())):
        assert not await calendar.sync_year(bad, 2027, NOW)
        assert path.read_bytes() == snapshot
    result = (await api_client.get("/api/season?season=2027")).json()
    assert result["synced_at"] == NOW.isoformat()
    events = result["races"]
    assert events[2]["practice1_start_utc"] == "2027-04-02T01:30:00+00:00"
    assert events[0]["sprint_qualifying_status"] == "cancelled"
    from app.services.prediction_notifications import _expected_result_fields
    fields = _expected_result_fields(events[0])
    assert "sprint_pole_driver" not in fields
    assert {"sprint_winner_driver", "pole_driver"} <= fields
    assert len(calendar.details(2027, 1)["sessions"]) == 4
    active = {kind: start for _, kind, start in upcoming_sessions(events[:1], NOW)}
    assert "sprint_quali" not in active
    assert active["practice1"].hour == 12
    revisions = await observe(2027, events, NOW)
    assert revisions[1, "practice1"]["revision"] == revisions[1, "sprint_quali"]["revision"] == 1
    assert revisions[1, "sprint_quali"]["cancelled"] == 1


@pytest.mark.asyncio
async def test_unstarted_weekend_does_not_fetch_results(api_client, monkeypatch):
    from app.api import miniapp_api as api

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(api, "datetime", Clock)
    for endpoint, loader in [
        ("race", "get_race_results_async"), ("quali", "get_quali_for_round_async"),
        ("sprint", "get_sprint_results_async"), ("sprint-quali", "get_sprint_quali_results_async"),
        ("practice", "get_practice_results_async"),
    ]:
        fetch = AsyncMock(side_effect=AssertionError("Unstarted session"))
        monkeypatch.setattr(api, loader, fetch)
        result = (await api_client.get(f"/api/{endpoint}-results?season=2027&round=1")).json()
        assert (result["season"], result["round"], result["results"]) == (2027, 1, [])
        fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_favorites_never_query_another_season(monkeypatch):
    import pandas as pd
    from app.handlers import favorites

    for kind, build in [("driver", favorites._build_drivers_keyboard), ("constructor", favorites._build_teams_keyboard)]:
        load = AsyncMock(return_value=pd.DataFrame())
        monkeypatch.setattr(favorites, f"get_{kind}_standings_async", load)
        await build(99)
        load.assert_awaited_once_with(datetime.now().year)


@pytest.mark.asyncio
async def test_roster_rejects_mismatched_year(monkeypatch):
    from app import f1_data

    monkeypatch.setattr(f1_data, "_profile_http_session", MagicMock())
    stale = {"MRData": {"DriverTable": {"season": "2026", "Drivers": [{"code": "AAA"}]},
                        "ConstructorTable": {"season": "2026", "Constructors": [{"name": "Old"}]}}}
    monkeypatch.setattr(f1_data, "_fetch_json", AsyncMock(return_value=stale))
    assert (await f1_data._get_drivers_list_ergast(2027)).empty
    assert (await f1_data._get_constructors_list_ergast(2027)).empty


@pytest.mark.parametrize("name, field", [("Race", "race_start_utc"), ("Qualifying", "quali_start_utc")])
def test_openf1_result_belongs_to_the_requested_gp(name, field):
    from app.f1_data import _openf1_match_round_from_schedule as match

    races = calendar.races(calendar.official(2027))
    for race in races:
        session = dict(year=2027, meeting_key=race["meeting_key"], session_name=name,
                       date_start=race[field], session_key=10, session_type=name)
        assert match(races, session, 2027, name) == race["round"]
        for mismatch in (dict(year=2026), dict(meeting_key=-1), dict(is_cancelled=True),
                         dict(session_name="Sprint" if name == "Race" else "Sprint Qualifying")):
            assert match(races, {**session, **mismatch}, 2027, name) is None


@pytest.mark.asyncio
async def test_worker_reports_failed_refresh_and_retries(monkeypatch):
    current = datetime.now(timezone.utc).year
    monkeypatch.setattr(calendar, "PUBLISHED", (current - 1, current, current + 1, current + 2))
    sync = AsyncMock(side_effect=[False, True, True, True])
    monkeypatch.setattr(calendar, "sync_year", sync)
    with pytest.raises(RuntimeError, match=str(current)):
        await calendar.sync_calendars()
    await calendar.sync_calendars()
    assert [call.args[1] for call in sync.await_args_list] == [current, current + 1] * 2
