"""UTC boundary tests use the same persistent scores as all three public boards."""
from datetime import datetime, timezone

import pytest

from app.services import game_seasons
from app.services.season_review import _game_sections


@pytest.mark.asyncio
async def test_archive_is_separate_from_play_and_personal_progress(api_client, db_session, monkeypatch):
    monkeypatch.setattr(game_seasons, "current_season", lambda: 2027)
    async with db_session.transaction() as conn:
        await conn.executemany(
            "INSERT INTO reaction_leaderboard_profiles(telegram_id,display_name,leaderboard_opt_in) VALUES (?,?,?)",
            [(999888, "Alex", 1), (123, "Robin", 1), (456, "Private", 0)])
        for when, delay, points in [("2026-12-31 23:59:59", 150, 42), ("2027-01-01 00:00:00", 180, 18)]:
            await conn.execute("INSERT INTO reaction_leaderboard_scores(telegram_id,time_ms,created_at) VALUES (999888,?,?)",
                               (delay, when))
            await conn.execute("""INSERT INTO race_game_scores(telegram_id,time_ms,created_at,telemetry_json)
                                  VALUES (999888,?,?,'[{},{}]')""", (delay * 300, when))
            await conn.execute("""INSERT INTO reflex_grid_scores(telegram_id,mode,difficulty,score,time_ms,created_at)
                                  VALUES (999888,'timed','hard',?,10000,?)""", (points, when))
            await conn.execute("""INSERT INTO reflex_grid_scores(telegram_id,mode,difficulty,score,time_ms,created_at)
                                  VALUES (999888,'endless','hard',10,?,?)""", (delay * 20, when))
        await conn.executemany("""INSERT INTO reaction_leaderboard_scores(telegram_id,time_ms,created_at)
                                  VALUES (?,?,'2026-12-31')""", [(123, 150), (456, 80)])
    for path, params, metric, before, after in (
        ("reaction-leaderboard", {}, "time_ms", 150, 180),
        ("race-game-leaderboard", {}, "time_ms", 45000, 54000),
        ("reflex-grid-leaderboard", {"mode": "timed", "difficulty": "hard"}, "score", 42, 18),
        ("reflex-grid-leaderboard", {"mode": "endless", "difficulty": "hard"}, "time_ms", 3000, 3600),
    ):
        url = "/api/" + path
        current = (await api_client.get(url, params=params)).json()
        old = (await api_client.get(url, params={**params, "season": 2026})).json()
        assert old["seasons"] == [2027, 2026] and old["current_season"] == current["season"] == 2027
        assert old["season"] == 2026 and old["me"][metric] == before and current["me"][metric] == after
        assert (await api_client.get(url, params={**params, "season": 2028})).status_code == 422
        if path == "race-game-leaderboard":
            for data in (old, current):
                assert data["progress"]["attempts"] == 1
                assert data["ghost"]["time_ms"] == data["me"]["time_ms"] == data["progress"]["recent"][0]["time_ms"]
        elif path == "reaction-leaderboard":
            assert [row["place"] for row in old["entries"]] == [1, 1]
            assert len(current["entries"]) == 1

    assert (await api_client.get("/api/race-game/ghost")).json()["ghost"]["time_ms"] == 54000
    sections = await _game_sections(db_session.conn, 2026, datetime(2027, 1, 2, tzinfo=timezone.utc))
    assert [section.slug for section in sections] == ["reaction", "reflex-timed", "reflex-endless", "emerald-legacy"]
    assert [section.rows[0]["value"] for section in sections] == ["150 мс", "42", "3.000 с", "00:45.000"]
