"""
Тесты API эндпоинтов (Mini App).
"""
import asyncio
from datetime import datetime, timezone, timedelta
import io
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image


@pytest.fixture
def comparison_sources(monkeypatch):
    """Official totals intentionally differ from race-only sums (sprints/adjustments)."""
    from app.api import miniapp_api
    drivers = AsyncMock(return_value=pd.DataFrame([
        {'driverCode':'VER','points':42}, {'driverCode':'NOR','points':57}, {'driverCode':'LEC','points':39},
    ]))
    teams = AsyncMock(return_value=pd.DataFrame([
        {'constructorName':'Red Bull','points':46}, {'constructorName':'McLaren','points':34},
    ]))
    monkeypatch.setattr(miniapp_api,'get_driver_standings_async',drivers)
    monkeypatch.setattr(miniapp_api,'get_constructor_standings_async',teams)
    monkeypatch.setattr(miniapp_api,'get_quali_for_round_async',AsyncMock(return_value=(1,[])))
    return drivers,teams


@pytest.fixture
def unpublished_schedule(monkeypatch):
    """Exercise the fixture's schedule provider without real calendar or worker files."""
    from app.api import miniapp_api as api
    monkeypatch.setattr(api.calendars, "PUBLISHED", ())
    monkeypatch.setattr(api.public_stats, "read", AsyncMock(return_value=None))


@pytest.mark.asyncio
async def test_api_season_schedule(api_client: AsyncClient):
    """GET /api/season — расписание сезона."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m, \
            patch("app.api.miniapp_api.get_season_schedule_short", return_value=[]):
        m.return_value = [
            {"round": 1, "date": "2024-03-02", "event_name": "Bahrain GP", "country": "Bahrain", "location": "Sakhir"},
        ]
        r = await api_client.get("/api/season", params={"season": 2024})
    assert r.status_code == 200
    data = r.json()
    assert data["season"] == 2024
    assert "races" in data
    assert len(data["races"]) >= 1


@pytest.mark.asyncio
async def test_api_season_default_year(api_client: AsyncClient):
    """GET /api/season без season — текущий год."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m, \
            patch("app.api.miniapp_api.get_season_schedule_short", return_value=[]):
        m.return_value = []
        r = await api_client.get("/api/season")
    assert r.status_code == 200
    assert r.json()["season"] == datetime.now().year


@pytest.mark.asyncio
@pytest.mark.usefixtures("unpublished_schedule")
async def test_api_season_completed_only_race_filters_future_rounds(api_client: AsyncClient):
    """GET /api/season?completed_only=1&session_type=race — возвращает только прошедшие этапы гонок."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m, \
            patch("app.api.miniapp_api.get_season_schedule_short", return_value=[]):
        m.return_value = [
            {
                "round": 1,
                "event_name": "Past GP",
                "race_start_utc": (now - timedelta(days=2)).isoformat(),
                "date": (now - timedelta(days=2)).date().isoformat(),
            },
            {
                "round": 2,
                "event_name": "Future GP",
                "race_start_utc": (now + timedelta(days=2)).isoformat(),
                "date": (now + timedelta(days=2)).date().isoformat(),
            },
        ]
        r = await api_client.get("/api/season", params={"season": now.year, "completed_only": True, "session_type": "race"})
    m.assert_awaited_once_with(now.year)
    assert r.status_code == 200
    data = r.json()
    assert len(data["races"]) == 1
    assert data["races"][0]["round"] == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("unpublished_schedule")
async def test_api_season_completed_only_quali_filters_by_quali_time(api_client: AsyncClient):
    """GET /api/season?completed_only=1&session_type=quali — фильтрует по времени квалификации."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m, \
            patch("app.api.miniapp_api.get_season_schedule_short", return_value=[]):
        m.return_value = [
            {
                "round": 5,
                "event_name": "Past Quali GP",
                "quali_start_utc": (now - timedelta(hours=3)).isoformat(),
                "date": now.date().isoformat(),
            },
            {
                "round": 6,
                "event_name": "Future Quali GP",
                "quali_start_utc": (now + timedelta(hours=4)).isoformat(),
                "date": (now + timedelta(days=1)).date().isoformat(),
            },
        ]
        r = await api_client.get("/api/season", params={"season": now.year, "completed_only": True, "session_type": "quali"})
    m.assert_awaited_once_with(now.year)
    assert r.status_code == 200
    data = r.json()
    assert len(data["races"]) == 1
    assert data["races"][0]["round"] == 5


@pytest.mark.asyncio
@pytest.mark.usefixtures("unpublished_schedule")
@pytest.mark.parametrize("session_type", ["sprint", "sprint_quali"])
async def test_api_season_sprint_archives_exclude_standard_weekends(
    api_client: AsyncClient,
    session_type: str,
):
    """Архивы спринтов содержат только этапы с официальным спринт-форматом."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as schedule, \
            patch("app.api.miniapp_api.get_season_schedule_short", return_value=[]):
        schedule.return_value = [
            {
                "round": 1,
                "event_name": "Standard GP",
                "date": (now - timedelta(days=8)).date().isoformat(),
                "quali_start_utc": (now - timedelta(days=9)).isoformat(),
            },
            {
                "round": 2,
                "event_name": "Sprint GP",
                "date": (now - timedelta(days=1)).date().isoformat(),
                "is_sprint_weekend": True,
                "sprint_quali_start_utc": (now - timedelta(days=2)).isoformat(),
                "sprint_start_utc": (now - timedelta(days=1, hours=4)).isoformat(),
            },
        ]
        response = await api_client.get(
            "/api/season",
            params={
                "season": now.year,
                "completed_only": True,
                "session_type": session_type,
            },
        )

    assert response.status_code == 200
    schedule.assert_awaited_once_with(now.year)
    assert [race["round"] for race in response.json()["races"]] == [2]


@pytest.mark.asyncio
async def test_api_drivers(api_client: AsyncClient):
    """GET /api/drivers — список пилотов."""
    with patch("app.api.miniapp_api.get_driver_standings_async", new_callable=AsyncMock) as m:
        m.return_value = pd.DataFrame([
            {"position": 1, "points": 100, "driverCode": "VER", "givenName": "Max", "familyName": "Verstappen",
             "constructorId": "red_bull", "constructorName": "Red Bull", "driverId": "verstappen", "permanentNumber": "1"},
        ])
        await api_client.post("/api/favorites/driver", json={"id": "VER"})
        r = await api_client.get("/api/drivers", params={"season": 2024})
        assert r.json()["drivers"][0]["is_favorite"] is True
    assert r.status_code == 200
    data = r.json()
    assert data["season"] == 2024
    assert "drivers" in data
    assert len(data["drivers"]) >= 1
    assert data["drivers"][0]["code"] == "VER"


@pytest.mark.asyncio
async def test_api_drivers_current_season_uses_latest_standings_not_last_race(api_client: AsyncClient):
    """GET /api/drivers (текущий сезон) — должен брать актуальный зачет (round=None), включая спринт-очки."""
    current_season = datetime.now().year
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api._get_last_completed_race_round_for_standings") as m_last_round, \
            patch("app.api.miniapp_api.get_driver_standings_async", new_callable=AsyncMock) as m_drivers:
        m_sched.return_value = [{"round": 2, "event_name": "Chinese GP"}]
        m_last_round.return_value = 1  # имитируем, что гонка не завершена, но спринт уже прошел
        m_drivers.return_value = pd.DataFrame([
            {"position": 1, "points": 33, "driverCode": "RUS", "givenName": "George", "familyName": "Russell",
             "constructorId": "mercedes", "constructorName": "Mercedes", "driverId": "russell", "permanentNumber": "63"},
        ])

        r = await api_client.get("/api/drivers", params={"season": current_season})

    assert r.status_code == 200
    # Ключевая проверка: round_number должен быть None, т.е. берём latest standings.
    assert m_drivers.await_args.args == (current_season, None)


@pytest.mark.asyncio
async def test_api_constructors(api_client: AsyncClient):
    """GET /api/constructors — список команд."""
    with patch("app.api.miniapp_api.get_constructor_standings_async", new_callable=AsyncMock) as m:
        m.return_value = pd.DataFrame([
            {"position": 1, "points": 180, "constructorId": "red_bull", "constructorName": "Red Bull"},
        ])
        await api_client.post("/api/favorites/team", json={"id": "Red Bull"})
        r = await api_client.get("/api/constructors", params={"season": 2024})
        assert r.json()["constructors"][0]["is_favorite"] is True
    assert r.status_code == 200
    data = r.json()
    assert "constructors" in data
    assert any(c["name"] == "Red Bull" for c in data["constructors"])


@pytest.mark.asyncio
async def test_api_driver_details_400(api_client: AsyncClient):
    """GET /api/driver-details без code/driverId — 400."""
    r = await api_client.get("/api/driver-details")
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_api_driver_details_404(api_client: AsyncClient):
    """GET /api/driver-details — пилот не найден."""
    with patch("app.api.miniapp_api.get_driver_details_async", new_callable=AsyncMock) as m:
        m.return_value = None
        r = await api_client.get("/api/driver-details", params={"code": "XXX"})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_api_driver_details_ok(api_client: AsyncClient):
    """GET /api/driver-details — успешный ответ."""
    with patch("app.api.miniapp_api.get_driver_details_async", new_callable=AsyncMock) as m:
        m.return_value = {
            "driver_id": "verstappen",
            "code": "VER",
            "name": "Max Verstappen",
            "nationality": "Dutch",
            "season_stats": [],
        }
        r = await api_client.get("/api/driver-details", params={"code": "VER", "season": 2024})
    assert r.status_code == 200
    assert r.json()["code"] == "VER"


@pytest.mark.asyncio
async def test_api_constructor_details_400(api_client: AsyncClient):
    """GET /api/constructor-details без constructorId — 400."""
    r = await api_client.get("/api/constructor-details")
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_api_constructor_details_ok(api_client: AsyncClient):
    """GET /api/constructor-details — успешный ответ."""
    with patch("app.api.miniapp_api.get_constructor_details_async", new_callable=AsyncMock) as m:
        m.return_value = {
            "constructor_id": "ferrari",
            "name": "Ferrari",
            "nationality": "Italian",
            "season_drivers": [],
        }
        r = await api_client.get("/api/constructor-details", params={"constructorId": "ferrari", "season": 2024})
    assert r.status_code == 200
    assert "ferrari" in r.json().get("constructor_id", "").lower()


@pytest.mark.asyncio
async def test_api_settings_get(api_client: AsyncClient):
    """GET /api/settings — настройки (с подменой auth)."""
    r = await api_client.get("/api/settings")
    assert r.status_code == 200
    data = r.json()
    assert "timezone" in data
    assert "notify_before" in data


@pytest.mark.asyncio
async def test_api_settings_get_guest_returns_defaults():
    """GET /api/settings без Telegram auth — дефолтные настройки гостя."""
    from app.api.miniapp_api import web_app

    transport = ASGITransport(app=web_app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30.0) as client:
        r = await client.get("/api/settings")

    assert r.status_code == 200
    assert r.json() == {"timezone": "UTC", "notify_before": 60, "notify_before_minutes": [60], "notifications_enabled": False, "reminder_sessions": 31, "results_spoiler": False}


@pytest.mark.asyncio
async def test_api_settings_save(api_client: AsyncClient):
    """POST /api/settings — сохранение настроек."""
    r = await api_client.post(
        "/api/settings",
        json={"timezone": "Europe/Moscow", "notify_before": 60, "notifications_enabled": True},
    )
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_api_favorites(api_client: AsyncClient):
    """GET /api/favorites — список избранного."""
    r = await api_client.get("/api/favorites")
    assert r.status_code == 200
    data = r.json()
    assert "drivers" in data
    assert "teams" in data


@pytest.mark.asyncio
async def test_api_toggle_favorite_driver(api_client: AsyncClient):
    """POST /api/favorites/driver — добавить/удалить пилота."""
    r = await api_client.post("/api/favorites/driver", json={"id": "VER"})
    assert r.status_code == 200
    data = r.json()
    assert data["status"] in ("added", "removed")
    assert data["id"] == "VER"


@pytest.mark.asyncio
async def test_api_toggle_favorite_team(api_client: AsyncClient):
    """POST /api/favorites/team — добавить/удалить команду."""
    r = await api_client.post("/api/favorites/team", json={"id": "Red Bull"})
    assert r.status_code == 200
    assert r.json()["status"] in ("added", "removed")


@pytest.mark.asyncio
async def test_api_next_race(api_client: AsyncClient):
    """GET /api/next-race — ближайшая гонка."""
    with patch("app.api.miniapp_api.build_next_race_payload", new_callable=AsyncMock) as m, \
         patch("app.api.miniapp_api.get_weekend_schedule",return_value=[]):
        m.return_value = {
            "status": "ok",
            "season": 2024,
            "round": 1,
            "event_name": "Bahrain GP",
            "country": "Bahrain",
            "location": "Sakhir",
            "date": "2024-03-02",
        }
        r = await api_client.get("/api/next-race", params={"season": 2024})
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["round"] == 1


@pytest.mark.asyncio
async def test_api_next_race_guest_without_auth():
    """GET /api/next-race без Telegram auth — публично доступен."""
    from app.api.miniapp_api import web_app

    web_app.dependency_overrides.clear()

    with patch("app.api.miniapp_api.build_next_race_payload", new_callable=AsyncMock) as m_next:
        m_next.return_value = {"status": "season_finished", "season": 2026, "round": None}
        transport = ASGITransport(app=web_app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=30.0) as client:
            r = await client.get("/api/next-race")

    assert r.status_code == 200
    assert r.json().get("status") == "season_finished"


@pytest.mark.asyncio
async def test_api_weekend_schedule(api_client: AsyncClient):
    """GET /api/weekend-schedule — расписание уикенда."""
    with patch("app.api.miniapp_api.get_weekend_schedule") as m:
        m.return_value = [
            {"name": "Practice 1", "utc_iso": "2024-03-01T10:00:00Z"},
            {"name": "Qualifying", "utc_iso": "2024-03-02T15:00:00Z"},
        ]
        r = await api_client.get("/api/weekend-schedule", params={"round_number": 1, "season": 2024})
    assert r.status_code == 200
    data = r.json()
    assert "sessions" in data
    assert len(data["sessions"]) >= 2


@pytest.mark.asyncio
async def test_api_votes_race(api_client: AsyncClient, completed_rounds):
    """POST /api/votes/race — оценка гонки."""
    r = await api_client.post("/api/votes/race", json={"season": 2024, "round": 1, "rating": 5})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_api_votes_race_invalid_rating(api_client: AsyncClient):
    """POST /api/votes/race — невалидный rating."""
    r = await api_client.post("/api/votes/race", json={"season": 2024, "round": 1, "rating": 10})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_api_votes_me(api_client: AsyncClient, completed_rounds):
    """GET /api/votes/me возвращает голос из гибридной веб/Telegram-сессии."""
    saved = await api_client.post(
        "/api/votes/race",
        json={"season": 2024, "round": 3, "rating": 4},
    )
    assert saved.status_code == 200
    r = await api_client.get("/api/votes/me", params={"season": 2024})
    assert r.status_code == 200
    data = r.json()
    assert data["race_votes"]["3"] == 4
    assert "driver_votes" in data


@pytest.mark.asyncio
async def test_game_profile_is_shared_by_all_leaderboards(api_client: AsyncClient, monkeypatch):
    """POST/GET игрового профиля сохраняет одно имя для всех мини-игр."""
    saved = await api_client.post(
        "/api/reaction-leaderboard/profile",
        json={"display_name": "Admin", "participate": True, "prompt_seen": True},
    )
    assert saved.status_code == 200
    assert saved.json()["profile"] == {
        "display_name": "Admin",
        "participate": True,
        "prompt_seen": True,
    }

    loaded = await api_client.get("/api/reaction-leaderboard/profile")
    assert loaded.status_code == 200
    assert loaded.json()["display_name"] == "Admin"

    clock = 100.0
    monkeypatch.setattr("app.db.attempt_time", lambda: clock)
    ticket = (await api_client.post("/api/game-attempts", json={"variant": "reaction"})).json()
    reaction = {**ticket, "time_ms": 245}
    endpoint = "/api/reaction-leaderboard/score"
    assert not (await api_client.post(endpoint, json=reaction)).json()["saved"]
    clock += 6
    reaction_score = await api_client.post(
        "/api/reaction-leaderboard/score",
        json=reaction,
    )
    assert reaction_score.status_code == 200
    assert reaction_score.json()["saved"] is True
    assert not (await api_client.post(endpoint, json=reaction)).json()["saved"]

    race_score = await api_client.post(
        "/api/race-game-leaderboard/score",
        json={
            "time_ms": 82_450,
            "track_id": "emerald-loop-v1",
            "telemetry": [
                {"t": 0, "x": 875, "y": 660, "rotation": 0},
                {"t": 82_450, "x": 875, "y": 660, "rotation": 0},
            ],
        },
    )
    assert race_score.status_code == 200
    assert race_score.json()["saved"] is True
    assert race_score.json()["leaderboard"]["me"]["time_ms"] == 82_450
    assert race_score.json()["leaderboard"]["entries"][0]["name"] == "Admin"

    race = await api_client.get("/api/race-game-leaderboard")
    assert race.status_code == 200
    assert "telegram_id" not in race.json()["entries"][0]
    assert race.json()["me"]["player_id"] == race.json()["entries"][0]["player_id"]
    assert race.json()["me"]["name"] == "Admin"
    assert race.json()["me"]["time_ms"] == 82_450
    assert race.json()["ghost"]["name"] == "Admin"
    assert race.json()["ghost"]["time_ms"] == 82_450
    assert len(race.json()["ghost"]["samples"]) == 2

    ticket = (await api_client.post("/api/game-attempts", json={"variant": "timed:easy"})).json()
    clock += 10
    invalid = {**ticket, "mode": "timed", "difficulty": "easy", "score": 7, "time_ms": 9999}
    assert not (await api_client.post("/api/reflex-grid-leaderboard/score", json=invalid)).json()["saved"]
    reflex_score = await api_client.post(
        "/api/reflex-grid-leaderboard/score",
        json={**ticket, "mode": "timed", "difficulty": "easy", "score": 7, "time_ms": 10_000},
    )
    assert reflex_score.status_code == 200
    assert reflex_score.json()["saved"] is True

    reflex = await api_client.get(
        "/api/reflex-grid-leaderboard",
        params={"mode": "timed", "difficulty": "easy"},
    )
    assert reflex.status_code == 200
    assert reflex.json()["me"]["name"] == "Admin"
    assert reflex.json()["me"]["score"] == 7


@pytest.mark.asyncio
async def test_game_profile_save_no_longer_returns_method_not_allowed(api_client: AsyncClient):
    """Маршрут сохранения имени принимает POST вместо ответа 405."""
    response = await api_client.post(
        "/api/reaction-leaderboard/profile",
        json={"display_name": "Pilot", "participate": False, "prompt_seen": True},
    )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_first_race_finish_needs_opt_in(api_client: AsyncClient):
    """A first-time race cannot publish a player without explicit consent."""
    score = await api_client.post(
        "/api/race-game-leaderboard/score",
        json={"time_ms": 81_250, "track_id": "emerald-loop-v1", "telemetry": []},
    )
    assert score.status_code == 200
    payload = score.json()
    assert not payload["saved"] and not payload["auto_enrolled"]
    assert payload["reason"] == "leaderboard_opted_out"
    assert payload["leaderboard"] is None
    profile = (await api_client.get("/api/reaction-leaderboard/profile")).json()
    assert not profile["participate"] and not profile["prompt_seen"]


@pytest.mark.asyncio
async def test_race_finish_respects_explicit_leaderboard_opt_out(api_client: AsyncClient):
    """Automatic enrollment must never override a profile that explicitly disabled participation."""
    profile = await api_client.post(
        "/api/reaction-leaderboard/profile",
        json={"display_name": "Private Pilot", "participate": False, "prompt_seen": True},
    )
    assert profile.status_code == 200

    score = await api_client.post(
        "/api/race-game-leaderboard/score",
        json={"time_ms": 79_500, "track_id": "emerald-loop-v1", "telemetry": []},
    )
    assert score.status_code == 200
    payload = score.json()
    assert payload["saved"] is False
    assert payload["auto_enrolled"] is False
    assert payload["reason"] == "leaderboard_opted_out"
    assert "отключено" in payload["message"].lower()
    assert payload["leaderboard"] is None

    enabled = await api_client.post(
        "/api/reaction-leaderboard/profile",
        json={"participate": True, "prompt_seen": True},
    )
    assert enabled.status_code == 200
    leaderboard = await api_client.get("/api/race-game-leaderboard")
    assert leaderboard.status_code == 200
    assert leaderboard.json()["entries"] == []


@pytest.mark.asyncio
async def test_race_game_rejects_invalid_ghost_telemetry(api_client: AsyncClient):
    """Ghost telemetry is bounded and must have a strictly increasing timeline."""
    response = await api_client.post(
        "/api/race-game-leaderboard/score",
        json={
            "time_ms": 80_000,
            "telemetry": [
                {"t": 100, "x": 875, "y": 660, "rotation": 0},
                {"t": 100, "x": 900, "y": 660, "rotation": 0},
            ],
        },
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_race_game_ghost_never_substitutes_a_slower_replay(api_client: AsyncClient):
    """The global-best toggle must not play a slower run under a leader's name."""
    profile = await api_client.post(
        "/api/reaction-leaderboard/profile",
        json={"display_name": "Ghost Pilot", "participate": True, "prompt_seen": True},
    )
    assert profile.status_code == 200

    legacy_best = await api_client.post(
        "/api/race-game-leaderboard/score",
        json={"time_ms": 70_000, "track_id": "emerald-loop-v1", "telemetry": []},
    )
    assert legacy_best.status_code == 200
    assert legacy_best.json()["saved"] is True

    replayable = await api_client.post(
        "/api/race-game-leaderboard/score",
        json={
            "time_ms": 75_000,
            "track_id": "emerald-loop-v1",
            "telemetry": [
                {"t": 0, "x": 875, "y": 660, "rotation": 0},
                {"t": 75_000, "x": 875, "y": 660, "rotation": 0},
            ],
        },
    )
    assert replayable.status_code == 200
    assert replayable.json()["saved"] is True

    leaderboard = await api_client.get("/api/race-game-leaderboard")
    assert leaderboard.status_code == 200
    payload = leaderboard.json()
    assert payload["entries"][0]["time_ms"] == 70_000
    assert payload["ghost"] is None


@pytest.mark.asyncio
async def test_api_votes_stats(api_client: AsyncClient):
    """GET /api/votes/stats — статистика оценок гонок."""
    with patch("app.api.miniapp_api.get_race_vote_stats", new_callable=AsyncMock) as m:
        m.return_value = [(1, 4.5, 10), (2, 4.2, 8)]
        r = await api_client.get("/api/votes/stats", params={"season": 2024})
    assert r.status_code == 200
    assert "stats" in r.json()


@pytest.mark.asyncio
async def test_api_votes_driver_stats(api_client: AsyncClient):
    """GET /api/votes/driver-stats — голоса за пилотов дня."""
    with patch("app.api.miniapp_api.get_driver_vote_stats", new_callable=AsyncMock) as m, \
            patch("app.api.miniapp_api.get_driver_vote_round_winners", new_callable=AsyncMock) as m_rounds:
        m.return_value = [("VER", 50), ("NOR", 30)]
        m_rounds.return_value = [(1, "VER", 7), (2, "NOR", 5)]
        r = await api_client.get("/api/votes/driver-stats", params={"season": 2024})
    assert r.status_code == 200
    assert r.json()["round_winners"] == [
        {"round": 1, "driver_code": "VER", "count": 7},
        {"round": 2, "driver_code": "NOR", "count": 5},
    ]


@pytest.mark.asyncio
async def test_api_compare(api_client: AsyncClient,comparison_sources):
    """GET /api/compare — сравнение пилотов."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m:
        m.return_value = [
            {"round": 1, "event_name": "Bahrain GP", "date": "2024-03-02"},
        ]
        with patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m2:
            m2.return_value = pd.DataFrame([
                {"Abbreviation": "VER", "Points": 25},
                {"Abbreviation": "NOR", "Points": 18},
            ])
            r = await api_client.get("/api/compare", params={"d1": "VER", "d2": "NOR", "season": 2024})
    assert r.status_code == 200
    data = r.json()
    assert "labels" in data
    assert "data1" in data
    assert "data2" in data
    assert data["data1"]["code"] == "VER"
    assert data['data1']['history'] == [25.0]
    assert data['data2']['history'] == [18.0]
    comparison_sources[0].assert_awaited_once_with(2024,None)


@pytest.mark.asyncio
async def test_api_compare_multi_returns_dynamic_driver_series(api_client: AsyncClient,comparison_sources):
    """GET /api/compare/multi загружает сезон один раз для произвольного числа пилотов."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m_race, \
            patch("app.api.miniapp_api.get_quali_for_round_async", new_callable=AsyncMock) as m_quali:
        m_sched.return_value = [
            {
                "round": 1,
                "event_name": "Bahrain Grand Prix",
                "date": (now - timedelta(days=7)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=7, hours=2)).isoformat(),
            },
            {
                "round": 2,
                "event_name": "Saudi Arabian Grand Prix",
                "date": (now - timedelta(days=1)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=1, hours=2)).isoformat(),
            },
        ]
        m_race.side_effect = [
            pd.DataFrame([
                {"Abbreviation": "VER", "Points": 25},
                {"Abbreviation": "NOR", "Points": 18},
                {"Abbreviation": "LEC", "Points": 15},
            ]),
            pd.DataFrame([
                {"Abbreviation": "VER", "Points": 12},
                {"Abbreviation": "NOR", "Points": 25},
                {"Abbreviation": "LEC", "Points": 18},
            ]),
        ]
        m_quali.side_effect = [
            (1, [
                {"position": 1, "driver": "LEC"},
                {"position": 2, "driver": "VER"},
                {"position": 3, "driver": "NOR"},
            ]),
            (2, [
                {"position": 1, "driver": "NOR"},
                {"position": 2, "driver": "VER"},
                {"position": 3, "driver": "LEC"},
            ]),
        ]

        response = await api_client.get(
            "/api/compare/multi",
            params={"drivers": "VER,NOR,LEC", "season": now.year},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["labels"] == ["Bahrain", "Saudi Arabian"]
    assert [series["code"] for series in payload["series"]] == ["VER", "NOR", "LEC"]
    assert [series['total_points'] for series in payload['series']] == [42.0,57.0,39.0]
    assert payload["series"][0]["history"] == [25.0, 12.0]
    assert payload["series"][0]["race_wins"] == 1
    assert payload["series"][1]["race_wins"] == 1
    assert payload["series"][1]["quali_wins"] == 1
    assert payload["series"][2]["quali_wins"] == 1


@pytest.mark.asyncio
async def test_api_compare_multi_supports_single_driver(api_client: AsyncClient):
    """Мультисравнение сохраняет рабочее состояние при одном выбранном пилоте."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m_race, \
            patch("app.api.miniapp_api.get_quali_for_round_async", new_callable=AsyncMock) as m_quali, \
            patch("app.api.miniapp_api.get_driver_standings_async", new_callable=AsyncMock) as m_standings:
        m_sched.return_value = [
            {"round": 1, "event_name": "Bahrain GP", "date": "2024-03-02"},
        ]
        m_race.return_value = pd.DataFrame([
            {"Abbreviation": "VER", "Points": 25},
        ])
        m_quali.return_value = (1, [{"position": 1, "driver": "VER"}])
        m_standings.return_value = pd.DataFrame([{"driverCode": "VER", "points": 25}])

        response = await api_client.get(
            "/api/compare/multi",
            params={"drivers": "VER", "season": 2024},
        )

    assert response.status_code == 200
    payload = response.json()
    assert len(payload["series"]) == 1
    assert payload["series"][0]["total_points"] == 25.0


@pytest.mark.asyncio
async def test_api_compare_prefers_quali_positions_for_q_score(api_client: AsyncClient,comparison_sources):
    """GET /api/compare — q_score считается по квалификации, даже если в race-данных нет Grid."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m_race, \
            patch("app.api.miniapp_api.get_quali_for_round_async", new_callable=AsyncMock) as m_quali:
        m_sched.return_value = [
            {
                "round": 1,
                "event_name": "Bahrain GP",
                "date": (now - timedelta(days=7)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=7, hours=2)).isoformat(),
            },
        ]
        # Нет Grid/GridPosition: старый алгоритм давал бы 0:0
        m_race.return_value = pd.DataFrame([
            {"Abbreviation": "VER", "Points": 25},
            {"Abbreviation": "NOR", "Points": 18},
        ])
        # По квалификации NOR выше VER => q_score = 0:1
        m_quali.return_value = (
            1,
            [
                {"position": 1, "driver": "NOR", "name": "Lando Norris", "best": "1:29.000"},
                {"position": 2, "driver": "VER", "name": "Max Verstappen", "best": "1:29.100"},
            ],
        )

        r = await api_client.get("/api/compare", params={"d1": "VER", "d2": "NOR", "season": now.year})

    assert r.status_code == 200
    data = r.json()
    assert data["q_score"] == [0, 1]


@pytest.mark.asyncio
async def test_api_compare_includes_recent_round_when_results_already_available(api_client: AsyncClient,comparison_sources):
    """GET /api/compare — не ждёт +1ч, если у только что завершившейся гонки уже есть результаты."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m_race, \
            patch("app.api.miniapp_api.get_quali_for_round_async", new_callable=AsyncMock) as m_quali:
        m_sched.return_value = [
            {
                "round": 1,
                "event_name": "Australian GP",
                "date": (now - timedelta(days=7)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=7, hours=2)).isoformat(),
            },
            {
                "round": 2,
                "event_name": "Chinese GP",
                "date": now.date().isoformat(),
                # Гонка стартовала 20 минут назад (раньше фильтр +1ч ее не включал)
                "race_start_utc": (now - timedelta(minutes=20)).isoformat(),
            },
        ]
        # Результаты есть для обоих этапов.
        async def race_side_effect(_season: int, round_num: int):
            if round_num == 1:
                return pd.DataFrame([
                    {"Abbreviation": "VER", "Points": 25},
                    {"Abbreviation": "NOR", "Points": 18},
                ])
            if round_num == 2:
                return pd.DataFrame([
                    {"Abbreviation": "VER", "Points": 12},
                    {"Abbreviation": "NOR", "Points": 15},
                ])
            return pd.DataFrame()

        m_race.side_effect = race_side_effect
        m_quali.side_effect = [
            (1, [{"position": 1, "driver": "VER"}, {"position": 2, "driver": "NOR"}]),
            (2, [{"position": 1, "driver": "NOR"}, {"position": 2, "driver": "VER"}]),
        ]

        r = await api_client.get("/api/compare", params={"d1": "VER", "d2": "NOR", "season": now.year})

    assert r.status_code == 200
    data = r.json()
    # Должны попасть оба этапа, включая только что завершившийся.
    assert len(data["labels"]) == 2
    assert data["data1"]["history"] == [25.0, 12.0]
    assert data["data2"]["history"] == [18.0, 15.0]


@pytest.mark.asyncio
async def test_api_compare_teams(api_client: AsyncClient,comparison_sources):
    """GET /api/compare/teams — сравнение команд."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m:
        m.return_value = [{"round": 1, "event_name": "Bahrain GP", "date": "2024-03-02"}]
        with patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m2:
            m2.return_value = pd.DataFrame([
                {"TeamName": "Red Bull", "Points": 43},
                {"TeamName": "McLaren", "Points": 30},
            ])
            r = await api_client.get("/api/compare/teams", params={"c1": "Red Bull", "c2": "McLaren", "season": 2024})
    assert r.status_code == 200
    data = r.json()
    assert "data1" in data
    assert "data2" in data
    assert data['data1']['history'] == [43.0]
    assert data['data2']['history'] == [30.0]
    comparison_sources[1].assert_awaited_once_with(2024,None)


@pytest.mark.asyncio
async def test_api_compare_teams_multi_returns_dynamic_series(api_client: AsyncClient):
    """Multi-team comparison returns one reactive series per selected constructor."""
    with patch(
        "app.api.miniapp_api.get_season_schedule_short_async",
        new_callable=AsyncMock,
    ) as schedule_mock:
        schedule_mock.return_value = [
            {"round": 1, "event_name": "Bahrain GP", "date": "2024-03-02"},
            {"round": 2, "event_name": "Saudi Arabian GP", "date": "2024-03-09"},
        ]
        with patch("app.api.miniapp_api.get_constructor_standings_async", new_callable=AsyncMock) as standings_mock, patch(
            "app.api.miniapp_api.get_race_results_async",
            new_callable=AsyncMock,
        ) as results_mock:
            standings_mock.return_value = pd.DataFrame([
                {"constructorName": "Red Bull", "points": 68},
                {"constructorName": "McLaren", "points": 68},
                {"constructorName": "Ferrari", "points": 58},
            ])
            results_mock.side_effect = [
                pd.DataFrame([
                    {"TeamName": "Red Bull", "Points": 43},
                    {"TeamName": "McLaren", "Points": 30},
                    {"TeamName": "Ferrari", "Points": 27},
                ]),
                pd.DataFrame([
                    {"TeamName": "Red Bull", "Points": 25},
                    {"TeamName": "McLaren", "Points": 38},
                    {"TeamName": "Ferrari", "Points": 31},
                ]),
            ]
            response = await api_client.get(
                "/api/compare/teams/multi",
                params={
                    "teams": "Red Bull,McLaren,Ferrari",
                    "season": 2024,
                },
            )

    assert response.status_code == 200
    data = response.json()
    assert len(data["labels"]) == 2
    assert [series["code"] for series in data["series"]] == [
        "Red Bull",
        "McLaren",
        "Ferrari",
    ]
    assert data["series"][0]["history"] == [43.0, 25.0]
    assert data["series"][1]["history"] == [30.0, 38.0]
    assert data["series"][2]["total_points"] == 58.0
    assert [series["race_wins"] for series in data["series"]] == [1, 1, 0]


@pytest.mark.asyncio
async def test_api_race_details(api_client: AsyncClient):
    """GET /api/race-details — детали этапа."""
    with patch("app.api.miniapp_api.get_event_details_async", new_callable=AsyncMock) as m:
        m.return_value = {
            "event_name": "Bahrain GP",
            "country": "Bahrain",
            "sessions": [{"name": "Race", "utc_iso": "2024-03-02T15:00:00Z"}],
        }
        r = await api_client.get("/api/race-details", params={"season": 2024, "round": 1})
    assert r.status_code == 200
    data = r.json()
    assert "event_name" in data


@pytest.mark.asyncio
async def test_api_race_details_404(api_client: AsyncClient):
    """GET /api/race-details — этап не найден."""
    with patch("app.api.miniapp_api.get_event_details_async", new_callable=AsyncMock) as m, \
         patch("app.api.miniapp_api.get_season_schedule_short_async",AsyncMock(return_value=[])):
        m.return_value = None
        r = await api_client.get("/api/race-details", params={"season": 2024, "round": 99})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_api_quali_results(api_client: AsyncClient):
    """GET /api/quali-results — результаты квалификации."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api._get_latest_quali_async", new_callable=AsyncMock) as m, \
            patch("app.api.miniapp_api.get_quali_for_round_async", new_callable=AsyncMock) as m_round:
        m.return_value = (
            1,
            [
                {"position": 1, "driver": "VER", "name": "Max Verstappen", "best": "1:29.0"},
            ],
        )
        m_round.return_value = m.return_value
        with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m2:
            m2.return_value = [{
                "round": 1,
                "event_name": "Bahrain GP",
                "quali_start_utc": (now - timedelta(hours=2)).isoformat(),
            }]
            r = await api_client.get("/api/quali-results")
    assert r.status_code == 200
    data = r.json()
    assert "results" in data
    assert data["round"] == 1
    m_round.assert_awaited_once_with(now.year, 1, limit=100)
    m.assert_not_awaited()


@pytest.mark.asyncio
async def test_api_practice_results_hides_fp2_fp3_on_sprint_weekend(api_client: AsyncClient):
    """Спринт-этап возвращает только FP1 и не запрашивает отсутствующую FP2."""
    now = datetime.now(timezone.utc)
    event = {
        "round": 2,
        "event_name": "Chinese GP",
        "date": now.date().isoformat(),
        "practice1_start_utc": (now - timedelta(hours=4)).isoformat(),
        "available_practice_sessions": [1],
        "is_sprint_weekend": True,
        "sprint_start_utc": (now + timedelta(hours=3)).isoformat(),
    }
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as schedule, \
            patch("app.api.miniapp_api.get_practice_results_async", new_callable=AsyncMock) as practice:
        schedule.return_value = [event]
        response = await api_client.get(
            "/api/practice-results",
            params={"season": now.year, "round": 2, "session": 2},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["available_sessions"] == [1]
    assert payload["is_sprint_weekend"] is True
    assert payload["results"] == []
    practice.assert_not_awaited()


@pytest.mark.asyncio
async def test_api_practice_results_returns_standard_fp3(api_client: AsyncClient):
    """Обычный этап поддерживает P1/P2/P3 и возвращает классификацию FP3."""
    now = datetime.now(timezone.utc)
    event = {
        "round": 4,
        "event_name": "Miami GP",
        "date": now.date().isoformat(),
        "practice1_start_utc": (now - timedelta(days=2)).isoformat(),
        "practice2_start_utc": (now - timedelta(days=1)).isoformat(),
        "practice3_start_utc": (now - timedelta(hours=2)).isoformat(),
        "available_practice_sessions": [1, 2, 3],
        "is_sprint_weekend": False,
    }
    rows = [{
        "position": 1,
        "driver": "NOR",
        "name": "Lando Norris",
        "team": "McLaren",
        "best": "1:28.500",
        "gap": "1:28.500",
        "laps": 21,
    }]
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as schedule, \
            patch("app.api.miniapp_api.get_practice_results_async", new_callable=AsyncMock) as practice:
        schedule.return_value = [event]
        practice.return_value = rows
        response = await api_client.get(
            "/api/practice-results",
            params={"season": now.year, "round": 4, "session": 3},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["session"] == 3
    assert payload["available_sessions"] == [1, 2, 3]
    assert payload["results"][0]["driver"] == "NOR"
    practice.assert_awaited_once_with(now.year, 4, 3, limit=100)


@pytest.mark.asyncio
async def test_api_latest_practice_falls_back_to_previous_available_round(api_client: AsyncClient):
    """Latest mode remains useful while the current round's provider is temporarily blocked."""
    now = datetime.now(timezone.utc)
    events = [
        {
            "round": 1,
            "event_name": "Previous GP",
            "date": (now - timedelta(days=14)).date().isoformat(),
            "practice1_start_utc": (now - timedelta(days=16)).isoformat(),
            "available_practice_sessions": [1, 2, 3],
        },
        {
            "round": 2,
            "event_name": "Current GP",
            "date": now.date().isoformat(),
            "practice1_start_utc": (now - timedelta(hours=4)).isoformat(),
            "available_practice_sessions": [1],
            "is_sprint_weekend": True,
        },
    ]
    rows = [{
        "position": 1,
        "driver": "VER",
        "name": "Max Verstappen",
        "team": "Red Bull Racing",
        "best": "1:30.000",
        "gap": "—",
        "laps": 20,
    }]
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as schedule, \
            patch("app.api.miniapp_api.get_practice_results_async", new_callable=AsyncMock) as practice:
        schedule.return_value = events
        practice.side_effect = [[], rows]
        response = await api_client.get(
            "/api/practice-results",
            params={"season": now.year, "session": 1},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["round"] == 1
    assert payload["requested_round"] == 2
    assert payload["data_fallback"] is True
    assert payload["race_info"]["event_name"] == "Previous GP"
    assert payload["results"][0]["driver"] == "VER"
    assert practice.await_count == 2


@pytest.mark.asyncio
@pytest.mark.usefixtures("unpublished_schedule")
async def test_api_sprint_results(api_client: AsyncClient):
    """GET /api/sprint-results — результаты последнего спринта."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m:
        m.return_value = [{
            "round": 1,
            "event_name": "Bahrain GP",
            "date": (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat(),
            "is_sprint_weekend": True,
        }]
        with patch("app.api.miniapp_api.get_sprint_results_async", new_callable=AsyncMock) as m2:
            m2.return_value = pd.DataFrame([
                {"Position": 1, "Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 8},
            ])
            r = await api_client.get("/api/sprint-results")
    assert r.status_code == 200
    data = r.json()
    assert "results" in data
    assert data.get("round") == 1
    m.assert_awaited_once_with(data["season"])
    m2.assert_awaited_once_with(data["season"], 1)
    assert data["results"][0]["code"] == "VER"


@pytest.mark.asyncio
@pytest.mark.usefixtures("unpublished_schedule")
async def test_api_sprint_quali_results(api_client: AsyncClient):
    """GET /api/sprint-quali-results — результаты последней спринт-квалификации."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m:
        m.return_value = [{
            "round": 1,
            "event_name": "Bahrain GP",
            "date": (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat(),
            "is_sprint_weekend": True,
        }]
        with patch("app.api.miniapp_api.get_sprint_quali_results_async", new_callable=AsyncMock) as m2:
            m2.return_value = [
                {"position": 1, "driver": "VER", "name": "Max Verstappen", "best": "1:29.0"},
            ]
            r = await api_client.get("/api/sprint-quali-results")
    assert r.status_code == 200
    data = r.json()
    assert "results" in data
    assert data.get("round") == 1
    m.assert_awaited_once_with(data["season"])
    m2.assert_awaited_once_with(data["season"], 1, limit=100)
    assert data["results"][0]["driver"] == "VER"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "provider"),
    [
        ("/api/sprint-results", "get_sprint_results_async"),
        ("/api/sprint-quali-results", "get_sprint_quali_results_async"),
    ],
)
async def test_sprint_result_endpoints_reject_standard_archive_rounds(
    api_client: AsyncClient,
    endpoint: str,
    provider: str,
):
    """Прямой запрос обычного этапа не запускает загрузчик спринт-результатов."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as schedule, \
            patch(f"app.api.miniapp_api.{provider}", new_callable=AsyncMock) as loader:
        schedule.return_value = [{
            "round": 3,
            "event_name": "Standard GP",
            "date": "2024-04-07",
            "is_sprint_weekend": False,
        }]
        response = await api_client.get(
            endpoint,
            params={"season": 2024, "round": 3},
        )

    assert response.status_code == 200
    assert response.json()["results"] == []
    loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_api_sprint_results_uses_sprint_time_even_if_race_date_future(api_client: AsyncClient):
    """GET /api/sprint-results — учитывает sprint_start_utc, даже если date этапа ещё в будущем."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m:
        m.return_value = [{
            "round": 7,
            "event_name": "Sprint Weekend GP",
            "date": (now + timedelta(days=1)).date().isoformat(),
            "sprint_start_utc": (now - timedelta(hours=2)).isoformat(),
        }]
        with patch("app.api.miniapp_api.get_sprint_results_async", new_callable=AsyncMock) as m2:
            m2.return_value = pd.DataFrame([
                {"Position": 1, "Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 8},
            ])
            r = await api_client.get("/api/sprint-results")
    assert r.status_code == 200
    data = r.json()
    assert "results" in data
    assert data.get("round") == 7


@pytest.mark.asyncio
async def test_api_sprint_quali_results_uses_sq_time_even_if_race_date_future(api_client: AsyncClient):
    """GET /api/sprint-quali-results — учитывает sprint_quali_start_utc, даже если date этапа в будущем."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m:
        m.return_value = [{
            "round": 7,
            "event_name": "Sprint Weekend GP",
            "date": (now + timedelta(days=1)).date().isoformat(),
            "sprint_quali_start_utc": (now - timedelta(hours=3)).isoformat(),
        }]
        with patch("app.api.miniapp_api.get_sprint_quali_results_async", new_callable=AsyncMock) as m2:
            m2.return_value = [
                {"position": 1, "driver": "VER", "name": "Max Verstappen", "best": "1:29.0"},
            ]
            r = await api_client.get("/api/sprint-quali-results")
    assert r.status_code == 200
    data = r.json()
    assert "results" in data
    assert data.get("round") == 7


@pytest.mark.asyncio
async def test_api_sprint_results_latest_ignores_new_standard_weekend(api_client: AsyncClient):
    """Latest спринт не заменяется более новым обычным этапом без спринта."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as schedule, \
            patch("app.api.miniapp_api.get_sprint_results_async", new_callable=AsyncMock) as sprint_results:
        schedule.return_value = [
            {
                "round": 9,
                "event_name": "British GP",
                "is_sprint_weekend": True,
                "sprint_start_utc": (now - timedelta(days=14)).isoformat(),
                "first_session_start_utc": (now - timedelta(days=16)).isoformat(),
            },
            {
                "round": 11,
                "event_name": "Hungarian GP",
                "is_sprint_weekend": False,
                "first_session_start_utc": (now - timedelta(hours=2)).isoformat(),
                "race_start_utc": (now + timedelta(days=2)).isoformat(),
            },
        ]
        sprint_results.return_value = pd.DataFrame([
            {
                "Position": 1,
                "Abbreviation": "NOR",
                "FirstName": "Lando",
                "LastName": "Norris",
                "TeamName": "McLaren",
                "Points": 8,
            },
        ])
        response = await api_client.get("/api/sprint-results", params={"season": now.year})

    assert response.status_code == 200
    payload = response.json()
    assert payload["round"] == 9
    assert payload["race_info"]["event_name"] == "British GP"
    assert payload["results"][0]["code"] == "NOR"


@pytest.mark.asyncio
async def test_api_sprint_quali_latest_ignores_new_standard_weekend(api_client: AsyncClient):
    """Latest спринт-квала не заменяется более новым обычным этапом."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as schedule, \
            patch("app.api.miniapp_api.get_sprint_quali_results_async", new_callable=AsyncMock) as sprint_quali:
        schedule.return_value = [
            {
                "round": 9,
                "event_name": "British GP",
                "is_sprint_weekend": True,
                "sprint_quali_start_utc": (now - timedelta(days=15)).isoformat(),
                "first_session_start_utc": (now - timedelta(days=16)).isoformat(),
            },
            {
                "round": 11,
                "event_name": "Hungarian GP",
                "is_sprint_weekend": False,
                "first_session_start_utc": (now - timedelta(hours=2)).isoformat(),
                "quali_start_utc": (now + timedelta(days=1)).isoformat(),
            },
        ]
        sprint_quali.return_value = [
            {
                "position": 1,
                "driver": "NOR",
                "name": "Lando Norris",
                "best": "1:25.000",
            },
        ]
        response = await api_client.get(
            "/api/sprint-quali-results",
            params={"season": now.year},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["round"] == 9
    assert payload["race_info"]["event_name"] == "British GP"
    assert payload["results"][0]["driver"] == "NOR"


@pytest.mark.asyncio
async def test_api_notifications_get(api_client: AsyncClient):
    """GET /api/settings/notifications."""
    r = await api_client.get("/api/settings/notifications")
    assert r.status_code == 200
    assert "is_enabled" in r.json()


@pytest.mark.asyncio
async def test_api_notifications_post(api_client: AsyncClient):
    """POST /api/settings/notifications."""
    r = await api_client.post("/api/settings/notifications", json={"is_enabled": True})
    assert r.status_code == 200
    assert r.json()["is_enabled"] is True


@pytest.mark.asyncio
async def test_api_race_results(api_client: AsyncClient):
    """GET /api/race-results — результаты последней гонки."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m:
        m.return_value = [
            {"round": 1, "date": "2024-03-02", "event_name": "Bahrain GP"},
        ]
        with patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m2:
            m2.return_value = pd.DataFrame([
                {"Position": 1, "Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 25},
            ])
            r = await api_client.get("/api/race-results")
    assert r.status_code == 200
    data = r.json()
    assert "results" in data
    assert "race_info" in data


@pytest.mark.asyncio
async def test_api_race_results_falls_back_to_previous_round_with_data(api_client: AsyncClient):
    """GET /api/race-results — если у последнего завершенного этапа пусто, берет предыдущий с данными."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m_race:
        m_sched.return_value = [
            {
                "round": 1,
                "event_name": "Australian GP",
                "date": (now - timedelta(days=14)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=14, hours=2)).isoformat(),
            },
            {
                "round": 2,
                "event_name": "Chinese GP",
                "date": (now - timedelta(days=7)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=7, hours=2)).isoformat(),
            },
        ]

        m_race.side_effect = [
            pd.DataFrame(),
            pd.DataFrame([
                {"Position": 1, "Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 25},
            ]),
        ]

        r = await api_client.get("/api/race-results")

    assert r.status_code == 200
    data = r.json()
    assert data["round"] == 1
    assert len(data["results"]) == 1


@pytest.mark.asyncio
async def test_api_race_results_preserves_available_previous_round_when_new_weekend_started(api_client: AsyncClient):
    """GET /api/race-results — начало нового уикенда не скрывает последнюю завершённую гонку."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m_race:
        m_sched.return_value = [
            {
                "round": 1,
                "event_name": "Bahrain GP",
                "date": (now - timedelta(days=7)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=7, hours=2)).isoformat(),
                "first_session_start_utc": (now - timedelta(days=9)).isoformat(),
            },
            {
                "round": 2,
                "event_name": "Saudi GP",
                "date": (now + timedelta(days=1)).date().isoformat(),
                "race_start_utc": (now + timedelta(days=1, hours=2)).isoformat(),
                "first_session_start_utc": (now - timedelta(hours=1)).isoformat(),  # новый уикенд уже начался
            },
        ]
        m_race.return_value = pd.DataFrame([
            {"Position": 1, "Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 25},
        ])
        r = await api_client.get("/api/race-results")
    assert r.status_code == 200
    data = r.json()
    assert data["round"] == 1
    assert len(data["results"]) == 1
    assert data["race_info"]["event_name"] == "Bahrain GP"


@pytest.mark.asyncio
async def test_api_quali_results_preserves_available_previous_round_when_new_weekend_started(api_client: AsyncClient):
    """GET /api/quali-results — начало нового уикенда не скрывает последнюю доступную квалификацию."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_cached_quali_results", new_callable=AsyncMock) as m_cached, \
            patch("app.api.miniapp_api._get_latest_quali_async", new_callable=AsyncMock) as m_latest, \
            patch("app.api.miniapp_api.get_quali_for_round_async", new_callable=AsyncMock) as m_quali_for_round:
        m_sched.return_value = [
            {"round": 1, "event_name": "Bahrain GP", "date": (now - timedelta(days=7)).date().isoformat(),
             "first_session_start_utc": (now - timedelta(days=9)).isoformat()},
            {"round": 2, "event_name": "Saudi GP", "date": (now + timedelta(days=1)).date().isoformat(),
             "first_session_start_utc": (now - timedelta(hours=1)).isoformat()},
        ]
        m_cached.return_value = None
        m_latest.return_value = (1, [{"position": 1, "driver": "VER", "name": "Max", "best": "1:29.0"}])
        m_quali_for_round.return_value = (
            1,
            [{"position": 1, "driver": "VER", "name": "Max Verstappen", "best": "1:29.0"}],
        )
        r = await api_client.get("/api/quali-results")
    assert r.status_code == 200
    data = r.json()
    assert data["round"] == 1
    assert len(data["results"]) == 1
    assert data["results"][0]["driver"] == "VER"


@pytest.mark.asyncio
async def test_api_quali_latest_replaces_stale_cached_round(api_client: AsyncClient):
    """Latest перепроверяет новый этап через тот же round-provider, что и Архив."""
    now = datetime.now(timezone.utc)
    cached = {
        "season": now.year,
        "round": 9,
        "race_info": {"event_name": "British GP"},
        "results": [{"position": 1, "driver": "OLD", "name": "Old Result", "best": "1:30.000"}],
    }
    latest_rows = [{"position": 1, "driver": "LEC", "name": "Charles Leclerc", "best": "1:28.100"}]
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as schedule, \
            patch("app.api.miniapp_api.get_cached_quali_results", new_callable=AsyncMock) as cache, \
            patch("app.api.miniapp_api._get_latest_quali_async", new_callable=AsyncMock) as latest, \
            patch("app.api.miniapp_api.get_quali_for_round_async", new_callable=AsyncMock) as exact, \
            patch("app.api.miniapp_api.set_cached_quali_results", new_callable=AsyncMock):
        schedule.return_value = [
            {
                "round": 9,
                "event_name": "British GP",
                "quali_start_utc": (now - timedelta(days=7)).isoformat(),
            },
            {
                "round": 10,
                "event_name": "Belgian GP",
                "quali_start_utc": (now - timedelta(hours=2)).isoformat(),
            },
        ]
        cache.return_value = cached
        latest.return_value = (10, latest_rows)
        exact.return_value = (10, latest_rows)

        response = await api_client.get("/api/quali-results", params={"season": now.year})

    assert response.status_code == 200
    payload = response.json()
    assert payload["round"] == 10
    assert payload["race_info"]["event_name"] == "Belgian GP"
    assert payload["results"][0]["driver"] == "LEC"
    exact.assert_awaited_once_with(now.year, 10, limit=100)


@pytest.mark.asyncio
async def test_api_sprint_results_preserves_available_previous_round_when_new_weekend_started(api_client: AsyncClient):
    """Начало нового уикенда не скрывает последний доступный спринт."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_sprint_results_async", new_callable=AsyncMock) as m_sprint:
        m_sched.return_value = [
            {"round": 1, "event_name": "Chinese GP", "date": (now - timedelta(days=7)).date().isoformat(),
             "sprint_start_utc": (now - timedelta(days=7, hours=3)).isoformat(),
             "first_session_start_utc": (now - timedelta(days=9)).isoformat()},
            {"round": 2, "event_name": "Miami GP", "date": (now + timedelta(days=1)).date().isoformat(),
             "sprint_start_utc": (now + timedelta(days=1, hours=1)).isoformat(),
             "first_session_start_utc": (now - timedelta(hours=1)).isoformat()},
        ]
        m_sprint.return_value = pd.DataFrame([
            {"Position": 1, "Abbreviation": "RUS", "FirstName": "George", "LastName": "Russell", "TeamName": "Mercedes", "Points": 8},
        ])
        r = await api_client.get("/api/sprint-results")
    assert r.status_code == 200
    data = r.json()
    assert len(data["results"]) == 1
    assert data["round"] == 1


@pytest.mark.asyncio
async def test_api_sprint_quali_results_preserves_available_previous_round_when_new_weekend_started(api_client: AsyncClient):
    """Начало нового уикенда не скрывает последний доступный спринт-квалификацию."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_sprint_quali_results_async", new_callable=AsyncMock) as m_sq:
        m_sched.return_value = [
            {"round": 1, "event_name": "Chinese GP", "date": (now - timedelta(days=7)).date().isoformat(),
             "sprint_quali_start_utc": (now - timedelta(days=7, hours=6)).isoformat(),
             "first_session_start_utc": (now - timedelta(days=9)).isoformat()},
            {"round": 2, "event_name": "Miami GP", "date": (now + timedelta(days=1)).date().isoformat(),
             "sprint_quali_start_utc": (now + timedelta(days=1, hours=2)).isoformat(),
             "first_session_start_utc": (now - timedelta(hours=1)).isoformat()},
        ]
        m_sq.return_value = [{"position": 1, "driver": "RUS", "name": "George", "best": "1:31.0"}]
        r = await api_client.get("/api/sprint-quali-results")
    assert r.status_code == 200
    data = r.json()
    assert len(data["results"]) == 1
    assert data["round"] == 1


@pytest.mark.asyncio
async def test_api_quali_results_archive_round_provider_error_returns_empty_not_500(api_client: AsyncClient):
    """GET /api/quali-results?round=N — при ошибке источника не падает 500, возвращает пустой ответ."""
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_quali_for_round_async", new_callable=AsyncMock) as m_quali:
        m_sched.return_value = [
            {"round": 24, "event_name": "Abu Dhabi Grand Prix", "date": "2026-12-06"},
        ]
        m_quali.side_effect = RuntimeError("provider temporary error")

        r = await api_client.get("/api/quali-results", params={"round": 24})

    assert r.status_code == 200
    data = r.json()
    assert data["results"] == []
    assert data["round"] == 24
    assert data["race_info"]["event_name"] == "Abu Dhabi Grand Prix"


@pytest.mark.asyncio
async def test_api_race_results_archive_round_bypasses_reset(api_client: AsyncClient):
    """GET /api/race-results?round=N — архивный запрос не скрывается reset-логикой нового уикенда."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m_race:
        m_sched.return_value = [
            {
                "round": 1,
                "event_name": "Australian Grand Prix",
                "date": (now - timedelta(days=14)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=14, hours=2)).isoformat(),
                "first_session_start_utc": (now - timedelta(days=16)).isoformat(),
            },
            {
                "round": 2,
                "event_name": "Chinese Grand Prix",
                "date": (now + timedelta(days=1)).date().isoformat(),
                "race_start_utc": (now + timedelta(days=1, hours=2)).isoformat(),
                "first_session_start_utc": (now - timedelta(hours=2)).isoformat(),
            },
        ]
        m_race.return_value = pd.DataFrame([
            {"Position": 1, "Abbreviation": "RUS", "FirstName": "George", "LastName": "Russell", "TeamName": "Mercedes", "Points": 25},
        ])

        r = await api_client.get("/api/race-results", params={"round": 1})

    assert r.status_code == 200
    data = r.json()
    assert data["round"] == 1
    assert len(data["results"]) == 1


@pytest.mark.asyncio
async def test_api_race_results_latest_falls_back_when_latest_round_incomplete(api_client: AsyncClient):
    """GET /api/race-results — если последний завершенный этап с неполными данными, берется предыдущий полный."""
    now = datetime.now(timezone.utc)
    with patch("app.api.miniapp_api.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.api.miniapp_api.get_race_results_async", new_callable=AsyncMock) as m_race:
        m_sched.return_value = [
            {
                "round": 1,
                "event_name": "Australian GP",
                "date": (now - timedelta(days=14)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=14, hours=2)).isoformat(),
            },
            {
                "round": 2,
                "event_name": "Chinese GP",
                "date": (now - timedelta(days=7)).date().isoformat(),
                "race_start_utc": (now - timedelta(days=7, hours=2)).isoformat(),
            },
        ]
        # Раунд 2 (latest) приходит "грязным" с '?', раунд 1 — корректный.
        m_race.side_effect = [
            pd.DataFrame([
                {"Position": 1, "Abbreviation": "?", "FirstName": "?", "LastName": "?", "TeamName": "Unknown", "Points": 25},
            ]),
            pd.DataFrame([
                {"Position": 1, "Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 25},
            ]),
        ]

        r = await api_client.get("/api/race-results")

    assert r.status_code == 200
    data = r.json()
    assert data["round"] == 1
    assert len(data["results"]) == 1
    assert data.get("data_incomplete") is False


@pytest.mark.asyncio
async def test_api_car_image_404(api_client: AsyncClient):
    """GET /api/car-image — машина не найдена."""
    with patch("app.api.miniapp_api.get_car_image_path") as m:
        m.return_value = None
        r = await api_client.get("/api/car-image", params={"team": "UnknownTeam"})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_api_team_logo_404(api_client: AsyncClient):
    """GET /api/team-logo — логотип не найден."""
    with patch("app.api.miniapp_api._get_team_logo") as m:
        m.return_value = None
        r = await api_client.get("/api/team-logo", params={"team": "Unknown"})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_api_pilot_portrait_uses_local_season_file_and_crops_head(api_client: AsyncClient):
    """
    GET /api/pilot-portrait — берёт локальный файл сезона и сильно кропает верх.
    Проверяем, что в выдаче остаётся «голова» (верхняя зона), а низ и середина отрезаются.
    """
    with tempfile.TemporaryDirectory() as tmp:
        project_root = Path(tmp)
        pilots_dir = project_root / "app" / "assets" / "2026" / "pilots"
        pilots_dir.mkdir(parents=True, exist_ok=True)

        # Верх (голова) — красный, средняя часть — зелёный, низ — синий.
        # Тест проверяет именно "высокий кроп":
        # - центр должен оставаться красным (голова),
        # - синяя нижняя часть не должна попадать в выдачу.
        img = Image.new("RGB", (120, 120), (0, 0, 0))
        for y in range(0, 30):
            for x in range(120):
                img.putpixel((x, y), (255, 0, 0))
        for y in range(30, 60):
            for x in range(120):
                img.putpixel((x, y), (0, 255, 0))
        for y in range(60, 120):
            for x in range(120):
                img.putpixel((x, y), (0, 0, 255))
        src_path = pilots_dir / "Max Verstappen.png"
        img.save(src_path)

        fallback_path = project_root / "app" / "assets" / "pilot" / "pilot.png"
        fallback_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (20, 20), (255, 0, 0)).save(fallback_path)

        with patch("app.api.miniapp_api.PROJECT_ROOT", project_root), \
             patch("app.api.miniapp_api.PILOT_FALLBACK_PATH", fallback_path):
            r = await api_client.get("/api/pilot-portrait", params={"season": 2026, "code": "VER", "name": "Max Verstappen"})

    assert r.status_code == 200
    assert r.headers.get("content-type", "").startswith("image/png")
    out = Image.open(io.BytesIO(r.content)).convert("RGB")
    # Без сплющивания: после кропа высота должна стать меньше исходной.
    assert out.size[0] == 120
    assert out.size[1] < 120

    top_px = out.getpixel((out.width // 2, max(1, out.height // 10)))
    mid_px = out.getpixel((out.width // 2, out.height // 2))
    bottom_px = out.getpixel((out.width // 2, max(0, out.height - 2)))

    # В верхней и центральной части должна преобладать "голова" (красный).
    assert top_px[0] > top_px[1] and top_px[0] > top_px[2]
    assert mid_px[0] > mid_px[1] and mid_px[0] > mid_px[2]
    # Внизу не должно быть синей зоны из нижней части оригинала.
    assert bottom_px[2] < bottom_px[1]


@pytest.mark.asyncio
async def test_api_pilot_portrait_preserves_ready_transparent_headshot(api_client: AsyncClient):
    """Готовый квадратный PNG с альфой не обрезается повторно."""
    with tempfile.TemporaryDirectory() as tmp:
        project_root = Path(tmp)
        pilots_dir = project_root / "app" / "assets" / "2025" / "pilots"
        pilots_dir.mkdir(parents=True, exist_ok=True)
        portrait = Image.new("RGBA", (96, 96), (230, 20, 20, 255))
        for x in range(96):
            portrait.putpixel((x, 0), (0, 0, 0, 0))
        portrait.save(pilots_dir / "Max Verstappen.png")

        fallback_path = project_root / "app" / "assets" / "pilot" / "pilot.png"
        fallback_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (20, 20), (255, 0, 0, 255)).save(fallback_path)

        with patch("app.api.miniapp_api.PROJECT_ROOT", project_root), \
             patch("app.api.miniapp_api.PILOT_FALLBACK_PATH", fallback_path):
            response = await api_client.get(
                "/api/pilot-portrait",
                params={"season": 2025, "code": "VER", "name": "Max Verstappen"},
            )

    assert response.status_code == 200
    output = Image.open(io.BytesIO(response.content)).convert("RGBA")
    assert output.size == (96, 96)
    assert output.getchannel("A").getextrema() == (0, 255)


@pytest.mark.asyncio
async def test_api_static_not_api_route(api_client: AsyncClient):
    """Запрос api/xxx без реального эндпоинта — 404."""
    r = await api_client.get("/api/nonexistent")
    assert r.status_code == 404


async def test_spa_confines_files_to_web_root(tmp_path, monkeypatch):
    from app.api import miniapp_api as api
    from fastapi import HTTPException
    root = tmp_path / "web"
    root.mkdir()
    (root / "index.html").write_text("home")
    (tmp_path / "outside").write_text("private")
    (root / "external").symlink_to(tmp_path / "outside")
    monkeypatch.setattr(api, "WEB_DIR", root)
    for route in ("", "season", "predictions"):
        response = await api.serve_mpa_or_static(route)
        assert response.path == str(root / "index.html")
        assert response.headers["cache-control"] == "no-cache"
    for path in ("../outside", str(tmp_path / "outside"), "external", "api/missing"):
        with pytest.raises(HTTPException) as error:
            await api.serve_mpa_or_static(path)
        assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_only_completed_round_and_classified_driver(api_client, completed_rounds):
    from datetime import datetime, timezone, timedelta
    body = {"season": 2026, "round": 1, "rating": 4}
    assert (await api_client.post("/api/votes/race", json={**body, "round": 8})).status_code == 422
    now = datetime.now(timezone.utc)
    completed_rounds[0]["race_start_utc"] = now.isoformat()
    assert (await api_client.post("/api/votes/race", json=body)).status_code == 409
    completed_rounds[0]["race_start_utc"] = (now - timedelta(hours=4)).isoformat()
    for code, status in (("XYZ", 422), ("NOR", 200)):
        response = await api_client.post("/api/votes/driver", json={"season": 2026, "round": 1, "driver_code": code})
        assert response.status_code == status
