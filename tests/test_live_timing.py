from datetime import datetime, timezone
import time
from unittest.mock import AsyncMock

import httpx
import pytest

from app.handlers.races import timing_text
from app.services import live_timing, session_alerts


@pytest.mark.asyncio
async def test_openf1_token_renewal_only_on_server(monkeypatch):
    from app.services import openf1_auth
    for key in ("OPENF1_ACCESS_TOKEN", "OPENF1_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENF1_USERNAME", "test")
    monkeypatch.setenv("OPENF1_PASSWORD", "test")
    monkeypatch.setattr(openf1_auth, "_access", None)
    monkeypatch.setattr(openf1_auth, "_refresh_at", 0)
    monkeypatch.setattr(openf1_auth, "wait_turn", AsyncMock())
    post = AsyncMock(side_effect=[httpx.Response(200, json={"access_token": str(i), "expires_in": 600})
                                  for i in [1, 2]])
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert await openf1_auth.access_token() == "1"
    assert await openf1_auth.access_token() == "1" and post.await_count == 1
    openf1_auth.invalidate("1")
    assert await openf1_auth.access_token() == "2"
    monkeypatch.setenv("OPENF1_ACCESS_TOKEN", "fixed")
    assert await openf1_auth.access_token() == "fixed" and post.await_count == 2


def clock(now):
    return dict(season=2027, round=2, event="Test <GP>", kind="race", label="Гонка",
                start=now-120, end=now+3600, confirmed_live=True)


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def feeds(now):
    return {
        "sessions": [dict(session_key=17, session_name="Race", date_start=iso(now-120))],
        "drivers": [dict(session_key=17, driver_number=i, full_name=name, name_acronym=code, team_name="Team")
                    for i, name, code in [(4, "Lando Norris", "NOR"), (16, "Charles Leclerc", "LEC")]],
        "position": [dict(session_key=17, driver_number=4, position=1, date=iso(now-7)),
                     dict(session_key=17, driver_number=16, position=2, date=iso(now-8)),
                     dict(session_key=17, driver_number=4, position=2, date=iso(now-12)),
                     dict(session_key=26, driver_number=99, position=1, date=iso(now))],
        "laps": [dict(session_key=17, driver_number=4, lap_number=1, date_start=iso(now-100), lap_duration=85.455),
                 dict(session_key=17, driver_number=4, lap_number=2, date_start=iso(now-11), lap_duration=None)],
        "intervals": [dict(session_key=17, driver_number=16, gap_to_leader=1.392, interval="+1 LAP", date=iso(now-4))],
        "race_control": [dict(session_key=17, flag="GREEN", scope="Track", date=iso(now-60)),
                         dict(session_key=17, flag="YELLOW", scope="Sector", date=iso(now-4))],
    }


def board(now):
    data = feeds(now)
    return live_timing.build_board(clock(now), 17, now, *(data[k] for k in
        ["drivers", "position", "laps", "intervals", "race_control"]))


def test_track_order_gaps_and_private_favorites():
    data = board(1800000000)
    assert data["status"] == "live" and data["lap"] == 2 and data["flag"] == "GREEN"
    lead, second = data["drivers"]
    assert lead["code"] == "NOR" and lead["last"] == lead["best"] == 85.455
    assert second["gap"] == "+1.392" and second["interval"] == "+1 LAP"
    assert "★" not in timing_text(data)
    assert "★" in timing_text(data, ["LEC"]) and "&lt;GP&gt;" in timing_text(data)


@pytest.mark.asyncio
async def test_last_race_keeps_its_live_window_when_no_starts_remain(monkeypatch):
    from app import f1_data
    now = datetime(2027, 12, 5, 14, tzinfo=timezone.utc)
    event = dict(season=2027, round=24, race_start_utc="2027-12-05T13:30:00Z")
    season = AsyncMock(side_effect=[[event], [event], []])
    monkeypatch.setattr(f1_data, "get_season_schedule_short_async", season)
    monkeypatch.setattr(f1_data, "get_testing_schedule_async", AsyncMock(return_value=[]))
    monkeypatch.setattr(session_alerts, "datetime", type("Clock", (), {"now": lambda tz: now}))
    timeline = await session_alerts.session_timeline()
    assert season.await_count == 1
    assert [live_timing.session_id(s) for s in timeline["sessions"]] == ["2027.24.race"]
    event["race_status"] = "finished"
    assert await session_alerts.session_timeline() == {"available": True, "sessions": []}
    season.assert_awaited_with(2028)


def test_extended_window_keeps_standings_but_new_start_drops_them():
    now = 1800000000
    data = board(now)
    extended = dict(clock(now), end=now+7200, confirmed_live=False)
    stale = live_timing._fallback(data, extended, "provider")
    assert stale["status"] == "stale" and stale["drivers"] == data["drivers"]
    assert stale["session"] == extended
    moved = dict(extended, start=now+300)
    assert not live_timing._fallback(data, moved, "provider")["drivers"]


@pytest.mark.asyncio
async def test_shared_snapshot_and_provider_failures(api_client, monkeypatch):
    now = int(time.time())
    source = feeds(now)
    timeline = dict(available=True, sessions=[clock(now)])
    monkeypatch.setattr(live_timing, "session_timeline", AsyncMock(return_value=timeline))

    async def get(path, status_sink, **params):
        if path not in source:
            status_sink["http_status"] = 401
        return source.get(path)

    mock = AsyncMock(side_effect=get)
    monkeypatch.setattr(live_timing, "_openf1_get", mock)
    result = await api_client.get("/api/v1/live-timing")
    assert result.status_code == 200 and result.json()["status"] == "live"
    assert result.json() == await live_timing.current_timing()
    assert mock.await_count == 6 and "source" not in result.json()
    del source["position"]
    previous = {"board": result.json()}
    stale, _ = await live_timing.refresh(previous, now)
    assert stale["board"]["status"] == "stale" and stale["board"]["reason"] == "access"
    source["sessions"][0]["session_name"] = "Practice 1"
    result, _ = await live_timing.refresh({}, now)
    assert result["board"]["status"] == "waiting" and not result["board"]["drivers"]
    timeline["sessions"][0]["start"] = now+60
    timeline["sessions"][0]["confirmed_live"] = False
    result, _ = await live_timing.refresh({}, now)
    assert result["board"]["status"] == "scheduled"
