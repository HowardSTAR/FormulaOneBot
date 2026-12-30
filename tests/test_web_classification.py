"""Offline regression checks for public classifications and comparisons."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from app import f1_data as data
from app.api import miniapp_api as api
from app.services.prediction_service import build_actual_answers, prediction_breakdown, PREDICTION_FIELDS


CODES = ["RUS", "LEC", "HAM", "NOR", "PIA", "ANT", "GAS", "LAW", "VER", "OCO"]


def sprint():
    return pd.DataFrame([
        {"Position": i, "Abbreviation": code, "Points": max(0, 9 - i),
         "TeamName": "Mercedes" if code == "RUS" else "", "Laps": 19,
         "Time": {1: pd.Timedelta(minutes=31), 2: pd.Timedelta(milliseconds=674)}.get(i)}
        for i, code in enumerate(CODES, 1)
    ] + [{"Position": 11, "Abbreviation": "HUL", "Points": 0, "Status": "Retired"}])


def schedule(monkeypatch, n=1):
    events = [{"round": i, "date": "2024-01-01", "event_name": f"GP {i}", "is_sprint_weekend": True}
              for i in range(1, n + 1)]
    monkeypatch.setattr(api, "get_season_schedule_short_async", AsyncMock(return_value=events))


@pytest.mark.asyncio
async def test_sprint_keeps_official_zero_fraction_gap_and_retirement(api_client, monkeypatch):
    schedule(monkeypatch, 2)
    rows = sprint()
    monkeypatch.setattr(api, "get_sprint_results_async", AsyncMock(return_value=rows))
    payload = (await api_client.get("/api/sprint-results?season=2024&round=2")).json()
    assert not payload["data_incomplete"]
    results = payload["results"]
    assert [row["points"] for row in results[:10]] == [8, 7, 6, 5, 4, 3, 2, 1, 0, 0]
    assert sum(row["points"] for row in results) == 36
    assert results[0]["time"] == "31:00.000" and results[0]["gap"] is None
    assert results[0]["laps"] == 19 and "laps" not in results[-1]
    assert results[1]["gap"] == "+0.674" and results[1]["time"] is None
    assert results[-1]["status"] == "Retired" and results[-1]["gap"] is results[-1]["time"] is None
    rows["Points"] = rows["Points"].astype(float)
    rows.loc[0, "Points"] = 4.5
    rows.loc[1, "Points"] = float("nan")
    rows.loc[2, "Points"] = float("inf")
    payload = (await api_client.get("/api/sprint-results?season=2024&round=2")).json()
    assert payload["data_incomplete"]
    assert [row["points"] for row in payload["results"][:3]] == [4.5, None, None]
    assert not data._complete_sprint_classification(rows)
    rows.drop(columns="Points", inplace=True)
    payload = (await api_client.get("/api/sprint-results?season=2024&round=2")).json()
    assert payload["data_incomplete"] and all(row["points"] is None for row in payload["results"])


@pytest.mark.asyncio
async def test_profile_uses_sprint_classification_and_fastest_laps(monkeypatch):
    async def lookup(session, path):
        if "/sprint.json" in path:
            return {"MRData": {"total": "2", "RaceTable": {"season": "2026", "Races": [
                {"round": "2", "SprintResults": [{"points": "8", "grid": "2", "position": "1"}]},
                {"round": "4", "SprintResults": [{"points": "0", "grid": "3", "position": "9"}]},
            ]}}}
        return {"MRData": {"DriverTable": {"Drivers": [{"driverId": "russell", "code": "RUS"}]}}}

    async def classification(year, rn, limit=100):
        return [{"driver": "RUS" if rn == 2 else "NOR", "position": 1}]

    monkeypatch.setattr(data, "_try_bases", lookup)
    monkeypatch.setattr(data, "get_sprint_quali_results_async", classification)
    race = {"season": "2026", "Results": [{"points": "12.5", "position": "4", "FastestLap": {"rank": "1"}}]}
    monkeypatch.setattr(data, "_fetch_json", AsyncMock(return_value={"MRData": {"RaceTable": {"Races": [race]}}}))
    monkeypatch.setattr(data, "_fetch_driver_career_results", AsyncMock(return_value=[]))
    monkeypatch.setattr(data, "_fetch_entrant_biography", AsyncMock(return_value={}))
    monkeypatch.setattr(data, "_fetch_driver_headshot", AsyncMock(return_value="local"))
    monkeypatch.setattr(data, "_count_driver_championships", AsyncMock(return_value=0))
    monkeypatch.setattr(data, "get_driver_standings_async", AsyncMock(return_value=pd.DataFrame([
        {"driverCode": "RUS", "driverId": "russell", "position": 2, "points": 77.5},
    ])))
    stats = (await data.get_driver_details_async("russell", 2026))["season_stats"]
    assert stats["grand_prix_points"] == 12.5 and stats["points"] == 77.5
    assert stats["fastest_laps"] == 1
    assert [stats["sprint_" + field] for field in ("races", "points", "wins", "podiums", "poles", "top10s")] == [2, 8, 1, 1, 1, 2]
    assert data._fastest_laps([{}]) is None
    assert data._fastest_laps([{"fastest_lap_rank": "4"}]) == 0


@pytest.mark.asyncio
async def test_unavailable_sprints_distinct_from_confirmed_empty(monkeypatch):
    fetch = AsyncMock(return_value=None)
    monkeypatch.setattr(data, "_try_bases", fetch)
    assert (await data._driver_sprint_stats(None, "russell", "RUS", 2026))["sprint_points"] is None
    fetch.return_value = {"MRData": {"total": "0", "RaceTable": {"Races": []}}}
    assert (await data._driver_sprint_stats(None, "russell", "RUS", 2026))["sprint_points"] == 0


@pytest.mark.parametrize("positions", [[2, 3, 4, 5, 6], [1, 2, 3, 3, 5], [1, 2, 3, 4, 5.2]])
def test_prediction_never_promotes_runner_up_or_duplicates(positions):
    race = pd.DataFrame({"Position": positions, "Abbreviation": CODES[:5]})
    qualifying = [{"position": 2, "driver": "RUS"}]
    answers = build_actual_answers(race, qualifying, qualifying, race.iloc[1:])
    for field in ("winner_driver", "pole_driver", "sprint_pole_driver", "sprint_winner_driver"):
        assert answers[field] is None
    prediction = dict.fromkeys(PREDICTION_FIELDS, "RUS")
    assert all(item["points"] == 0 and item["status"] == "unavailable"
               for item in prediction_breakdown(prediction, answers))


def test_team_identity_excludes_empty_values_and_prefers_season_id():
    assert not api._team_matches("RB F1 Team", "Red Bull Racing Honda RBPT")
    assert api._team_matches("RB F1 Team", "  Racing  Bulls   ")
    assert not api._team_matches("Ferrari", "   ")
    assert not api._team_matches("McLaren", pd.NA)
    frame = pd.DataFrame([{"constructorId": "rb", "TeamName": "Outdated", "Points": 3},
                          {"constructorId": "red_bull", "TeamName": "RB", "Points": 15}])
    assert api._team_points_for_comparison(frame, "RB F1 Team", "rb") == 3


@pytest.mark.asyncio
async def test_comparison_gaps_do_not_change_real_zeros_or_award_wins(monkeypatch):
    schedule(monkeypatch, 4)
    driver_standings = pd.DataFrame([{"driverCode": "RUS", "points": 45}, {"driverCode": "NOR", "points": 20}])
    team_standings = pd.DataFrame([{"constructorName": "RB F1 Team", "constructorId": "rb", "points": 30},
                                   {"constructorName": "Red Bull", "constructorId": "red_bull", "points": 31}])
    monkeypatch.setattr(api, "get_driver_standings_async", AsyncMock(return_value=driver_standings))
    monkeypatch.setattr(api, "get_constructor_standings_async", AsyncMock(return_value=team_standings))
    quali = AsyncMock(return_value=[])
    monkeypatch.setattr(api, "get_quali_for_round_async", quali)

    async def results(season, rn):
        if rn == 4:
            raise TimeoutError
        return pd.DataFrame([
            {"Abbreviation": "RUS", "TeamName": "Racing Bulls", "Points": 8 if rn == 1 else 0, "DataComplete": rn != 2},
            {"Abbreviation": "NOR", "TeamName": "Red Bull Racing Honda RBPT", "Points": 10, "DataComplete": rn != 2},
            {"Abbreviation": "VER", "TeamName": "", "Points": 25, "DataComplete": rn != 2},
        ])

    monkeypatch.setattr(api, "get_race_results_async", results)
    drivers = await api._build_driver_comparison(["RUS", "NOR"], 2024)
    teams = await api._build_team_comparison(["RB F1 Team", "Red Bull"], 2024)
    for result in (drivers, teams):
        assert result["data_incomplete"]
        first, second = result["series"]
        assert first["history"] == [8, None, 0, None]
        assert first["average_points"] == 4 and first["race_samples"] == 2
        assert second["history"] == [10, None, 10, None]
        assert second["race_wins"] == 2 and first["race_wins"] == 0
    assert [call.args[1] for call in quali.await_args_list] == [1, 3]


@pytest.mark.asyncio
async def test_comparison_coalesces_and_caches_all_24_rounds(monkeypatch):
    then = datetime(2024, 1, 1, tzinfo=timezone.utc)
    events = [{"round": rn, "date": "2024-09-01", "quali_start_utc": (then + timedelta(days=rn)).isoformat()}
              for rn in range(1, 25)]
    sessions = [{"session_key": event["round"], "session_name": "Qualifying", "date_start": event["quali_start_utc"]}
                for event in events]
    mock_schedule = AsyncMock(return_value=events)
    monkeypatch.setattr(api, "get_season_schedule_short_async", mock_schedule)
    monkeypatch.setattr(data, "get_season_schedule_short_async", mock_schedule)
    monkeypatch.setattr(api, "get_driver_standings_async", AsyncMock(return_value=pd.DataFrame([
        {"driverCode": "RUS", "points": 100}, {"driverCode": "LEC", "points": 80},
    ])))
    active = peak = 0
    calls = Counter()

    async def openf1(path, **kwargs):
        nonlocal active, peak
        calls[path] += 1
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0)
        active -= 1
        if path == "sessions":
            return sessions
        if path == "session_result":
            return [{"position": i, "driver_number": i} for i in range(1, 11)]
        assert path == "drivers" and "session_key" in kwargs
        return [{"driver_number": i, "name_acronym": code, "full_name": f"Name {code}"}
                for i, code in enumerate(CODES, 1)]

    race = AsyncMock(return_value=sprint())
    monkeypatch.setattr(data, "_run_sync", race)
    monkeypatch.setattr(data, "_openf1_get", openf1)
    async def compare():
        return await api._build_driver_comparison(["RUS", "LEC"], 2024)
    first, concurrent = await asyncio.gather(compare(), compare())
    assert first == concurrent == await compare()
    assert first["series"][0]["quali_wins"] == 24
    assert calls == {"sessions": 1, "session_result": 24, "drivers": 24}
    assert race.await_count == 24 and peak <= 3


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [True, False])
async def test_all_classifications_share_database_favorites(api_client, db_session, monkeypatch, linked):
    schedule(monkeypatch)
    if not linked:
        await db_session.conn.execute("UPDATE users SET telegram_id=NULL, email='fan@example.test'")
        api.web_app.dependency_overrides[api.get_optional_user_id] = lambda: None
    await db_session.conn.execute("INSERT INTO favorite_drivers(user_id,driver_code) SELECT id,'RUS' FROM users")
    await db_session.conn.execute("INSERT INTO favorite_teams(user_id,constructor_name) SELECT id,'Mercedes' FROM users")
    await db_session.conn.commit()
    rows = [{"driver": "RUS", "position": 1, "team": "Mercedes"}]
    for loader in ("get_race_results_async", "get_sprint_results_async"):
        monkeypatch.setattr(api, loader, AsyncMock(return_value=sprint()))
    for loader in ("get_sprint_quali_results_async", "get_practice_results_async"):
        monkeypatch.setattr(api, loader, AsyncMock(return_value=rows))
    monkeypatch.setattr(api, "get_quali_for_round_async", AsyncMock(return_value=(1, rows)))
    for kind in ("race", "sprint", "quali", "sprint-quali", "practice"):
        response = await api_client.get(f"/api/{kind}-results?season=2024&round=1")
        winner = response.json()["results"][0]
        assert winner["is_favorite_driver"] and winner["is_favorite_team"]
    assert "is_favorite_driver" not in rows[0]


@pytest.mark.asyncio
async def test_settings_validate_without_partial_updates(api_client, db_session):
    await db_session.conn.execute("UPDATE users SET telegram_id=NULL, email='fan@example.test'")
    await db_session.conn.commit()
    before = (await api_client.get("/api/account/settings")).json()
    valid = {"timezone": "UTC", "notify_before": 60}
    for field, value in (("timezone", "Invalid/Test"), ("timezone", "/etc/passwd"),
                         ("notify_before", -12), ("notify_before", 11), ("notify_before", "15")):
        response = await api_client.post("/api/account/settings", json=valid | {field: value})
        assert response.status_code == 422 and response.json()["detail"][0]["loc"][-1] == field
    assert (await api_client.post("/api/account/settings", json=valid | {"notification_channel": "telegram"})).status_code == 409
    assert (await api_client.post("/api/account/companion", json={"channel": "telegram"})).status_code == 409
    assert (await api_client.get("/api/account/settings")).json() == before
    assert (await api_client.post("/api/account/settings", json=valid | {"notification_channel": "inbox"})).status_code == 200
    assert await (await db_session.conn.execute("SELECT user_id FROM web_notification_members")).fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["drivers", "constructors"])
async def test_preseason_has_no_leader(api_client, monkeypatch, kind):
    class Empty:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        def get(self, *args, **kwargs):
            raise RuntimeError("no standings")
    monkeypatch.setattr(data, "_profile_http_session", Empty)
    monkeypatch.setattr(data, "_is_preseason", AsyncMock(return_value=True))
    monkeypatch.setattr(data, f"_get_{kind}_list_ergast", AsyncMock(return_value=pd.DataFrame([
        {"driverCode": "RUS", "constructorName": "Mercedes", "position": 1, "points": 0},
        {"driverCode": "LEC", "constructorName": "Ferrari", "position": 2, "points": 0},
    ])))
    response = (await api_client.get(f"/api/{kind}?season={datetime.now().year}")).json()
    assert response["preseason"] and response["round"] is None
    assert [entry["position"] for entry in response[kind]] == [None, None]


@pytest.mark.asyncio
async def test_latest_result_previous_season_cache_and_cancellation(api_client, monkeypatch):
    year = datetime.now(timezone.utc).year
    then = datetime(year - 1, 12, 1, tzinfo=timezone.utc)
    events = [{"round": 23, "event_name": "Round 23",
               "practice2_start_utc": then.isoformat(), "quali_start_utc": (then + timedelta(days=1)).isoformat(),
               "race_start_utc": (then + timedelta(days=2)).isoformat()},
              {"round": 24, "is_cancelled": True, "race_start_utc": (then + timedelta(days=7)).isoformat()}]
    monkeypatch.setattr(api, "get_season_schedule_short_async", AsyncMock(side_effect=[[], events]))
    rows = sprint()
    rows["DataComplete"] = False
    monkeypatch.setattr(api, "get_race_results_async", AsyncMock(return_value=rows))
    monkeypatch.setattr(api, "get_quali_for_round_async", AsyncMock(return_value=(23, [])))
    practice = AsyncMock(return_value=[{"driver": code, "position": i} for i, code in enumerate(CODES, 1)])
    monkeypatch.setattr(api, "get_practice_results_async", practice)
    expected = {"season": year - 1, "round": 23, "race_name": "Round 23", "session": "practice",
                "practice": 2, "top": CODES[:3]}
    for _ in range(2):
        assert (await api_client.get("/api/latest-result")).json() == expected
    practice.assert_awaited_once_with(year - 1, 23, 2, limit=100)


def test_roster_and_first_official_round_never_share_positions():
    roster = pd.DataFrame([{"position": 1, "points": 0.0}, {"position": 2, "points": 0.0}])
    published = roster.copy()
    published.loc[0, "points"] = 25.0
    pre = data._published_standings(roster, "0")
    assert pre.attrs["preseason"] and pre["position"].tolist() == [0, 0]
    table = data._published_standings(published, "1")
    assert table.attrs == {"round": 1} and table["position"].tolist() == [1, 2]


@pytest.mark.asyncio
async def test_no_race_samples_do_not_start_qualifying_or_turn_into_zero(monkeypatch):
    schedule(monkeypatch, 3)
    standings = pd.DataFrame([{"driverCode": "RUS", "points": 8}])
    monkeypatch.setattr(api, "get_driver_standings_async", AsyncMock(return_value=standings))
    monkeypatch.setattr(api, "get_race_results_async", AsyncMock(side_effect=[
        None, pd.DataFrame(), pd.DataFrame([{"Abbreviation": "RUS", "Points": float("nan")}]),
    ]))
    quali = AsyncMock()
    monkeypatch.setattr(api, "get_quali_for_round_async", quali)
    result = await api._build_driver_comparison(["RUS"], 2024)
    quali.assert_not_called()
    assert result["data_incomplete"]
    series = result["series"][0]
    assert series["race_samples"] == 0 and series["average_points"] is None
    assert series["history"] == [None] * 3 and series["total_points"] == 8
