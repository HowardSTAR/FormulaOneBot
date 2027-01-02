"""Public archive screens consume worker snapshots without contacting a provider."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from app.services import public_stats, standings_history as history

pytestmark = pytest.mark.asyncio


def publish(season, kind, value, identifier=""):
    public_stats._write(public_stats._key(season, kind, identifier), value, None)


@pytest.fixture
def offline(monkeypatch):
    source = AsyncMock(side_effect=AssertionError("unexpected archive request"))
    monkeypatch.setattr(history, "load_history_year", source)
    monkeypatch.setattr(history, "_load_driver_races", source)
    return source


@pytest.mark.parametrize("kind", ["drivers", "constructors"])
async def test_history_returns_current_and_archived_standings_without_blocking_on_gap(monkeypatch, kind, offline):
    year = datetime.now(timezone.utc).year
    request = AsyncMock()
    monkeypatch.setattr(public_stats, "request_season", request)
    publish(year, f"history-{kind}", [{"id": "test", "name": "Latest", "points": 0}])
    publish(year - 1, f"history-{kind}", [{"id": "test", "name": "Prior", "points": 8.5}])
    result = await history.get_standings_history(kind, ["test"], year - 2, year)
    record = result["series"][0]
    assert record["name"] == "Latest"
    assert [s["status"] for s in record["seasons"]] == ["unavailable", "available", "available"]
    assert [s["current"] for s in record["seasons"]] == [False, False, True]
    assert record["seasons"][0]["standing"] is None
    assert record["seasons"][1]["standing"]["points"] == 8.5
    assert record["seasons"][2]["standing"]["points"] == 0
    request.assert_awaited_once_with(year - 2)
    offline.assert_not_awaited()


async def test_driver_rounds_respect_archive_identity_cancellation_nonstarts_and_updates(offline):
    standing = {"id": "hill", "name": "Graham Hill", "round": 5, "points": 20}
    publish(1962, "history-drivers", [standing])
    publish(1962, "schedule", [{"round": 1, "event_name": "First GP"}, {"round": 3, "is_cancelled": True}])

    def result(number, driver_id, position, classified, points):
        publish(1962, "race", pd.DataFrame([{
            "DriverId": driver_id, "Abbreviation": "HIL", "Position": position,
            "ClassifiedPosition": classified, "Points": points,
        }]), number)

    result(1, "hill", 2, "2", 5.5)
    result(2, "phil_hill", 1, "1", 10)
    result(4, "hill", 14, "R", 0)
    result(5, "hill", 15, "W", 0)
    response = await history.driver_season(1962, "hill")
    assert response["standing"] == standing
    first, missed, cancelled, retired, withdrew = response["races"]
    assert first == {"finish": 2, "started": True, "race": "First GP", "points": 5.5}
    assert missed is None and cancelled is None
    assert retired["finish"] is None and retired["started"]
    assert withdrew["finish"] is None and not withdrew["started"]
    result(1, "hill", 1, "1", 9)
    assert (await history.driver_season(1962, "hill"))["races"][0]["points"] == 9
    offline.assert_not_awaited()


async def test_driver_season_maps_code_from_same_season_roster(offline):
    publish(2020, "history-drivers", [{"id": "russell", "round": 1}])
    publish(2020, "drivers", pd.DataFrame([{"driverId": "russell", "driverCode": "RUS"}]))
    publish(2020, "race", pd.DataFrame([{"Abbreviation": "RUS", "Position": 9, "Points": 2,
                                       "Status": "+1 Lap"}]), 1)
    result = await history.driver_season(2020, "russell")
    assert result["races"][0]["finish"] == 9
    offline.assert_not_awaited()


async def test_official_table_is_available_while_full_archive_is_pending(offline):
    roster = pd.DataFrame([{
        "driverId": "russell", "driverCode": "RUS", "givenName": "George", "familyName": "Russell",
        "points": 0, "position": 11, "wins": 0, "constructorName": "Williams",
    }])
    roster.attrs["round"] = 1
    publish(2020, "drivers", roster)
    publish(2020, "race", pd.DataFrame([{"Abbreviation": "RUS", "Position": 11, "Points": 0}]), 1)
    result = await history.driver_season(2020, "russell")
    assert result["standing"]["teams"] == ["Williams"]
    assert result["races"][0]["finish"] == 11
    assert result["races"][0]["points"] == 0
    roster.attrs["preseason"] = True
    publish(2019, "drivers", roster)
    archive = await history.get_standings_history("drivers", ["russell"], 2019, 2020)
    assert [entry["status"] for entry in archive["years"]] == ["unavailable", "available"]
    offline.assert_not_awaited()


@pytest.mark.parametrize("fault", ["gap", "duplicate_code", "incomplete"])
async def test_unreliable_classification_uses_original_archive_instead_of_inventing_scores(monkeypatch, fault):
    request = AsyncMock()
    fallback = AsyncMock(return_value=[{"points": 10}])
    monkeypatch.setattr(public_stats, "request_season", request)
    monkeypatch.setattr(history, "_load_driver_races", fallback)
    rows = [{"id": "hill", "code": "HIL", "round": 1}]
    if fault == "duplicate_code":
        rows.append({"id": "phil_hill", "code": "HIL", "round": 1})
    if fault != "gap":
        publish(1962, "race", pd.DataFrame([{"Abbreviation": "HIL", "Position": 1, "Points": 9,
                                            "DataComplete": fault != "incomplete"}]), 1)
    publish(1962, "history-drivers", rows)
    assert (await history.driver_season(1962, "hill"))["races"] == [{"points": 10}]
    request.assert_awaited_once_with(1962)
    fallback.assert_awaited_once_with(1962, "hill", 1)


async def test_cold_driver_archive_queues_once_and_recovers(monkeypatch):
    request = AsyncMock()
    monkeypatch.setattr(public_stats, "request_season", request)
    monkeypatch.setattr(history, "load_history_year", AsyncMock(return_value=[{"id": "hill", "round": 1}]))
    monkeypatch.setattr(history, "_load_driver_races", AsyncMock(return_value=[{"points": 6}]))
    assert (await history.driver_season(1962, "hill"))["races"] == [{"points": 6}]
    request.assert_awaited_once_with(1962)


async def test_new_champions_use_published_winner_identity_and_skip_current_year(monkeypatch, offline):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 4, 1, tzinfo=tz)

    monkeypatch.setattr(history, "datetime", Clock)
    monkeypatch.setattr(history, "_read_titles", lambda: {"drivers:2026": "test", "drivers:2027": "latest"})
    publish(2026, "history-drivers", [{"id": "test", "name": "New Winner", "code": "NEW"}])
    champions = {item["driverId"]: item for item in await history.driver_champions()}
    assert champions["test"] == {"driverId": "test", "name": "New Winner", "code": "NEW", "years": [2026]}
    assert "latest" not in champions
    offline.assert_not_awaited()
