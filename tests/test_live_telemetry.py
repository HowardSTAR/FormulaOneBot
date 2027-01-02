import json
import math
import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from app.db import db
from app.services import live_telemetry as stream, live_timing


def samples(now):
    def row(offset, **values):
        date = datetime.fromtimestamp(now + offset, timezone.utc).isoformat()
        return dict(date=date, session_key=17, driver_number=4, **values)
    outline = [row(-100+i/4, x=round(800*math.cos(i*math.tau/360)),
                   y=round(400*math.sin(i*math.tau/360))) for i in range(361)]
    source = {"key": 17, "references": [[90, 4, now-100]], "roster": [row(0, team_colour="F89014")]}
    board = dict(status="live", updated=now,
                 session=dict(season=2027, round=1, kind="race", start=now-120, end=now+3600),
                 drivers=[dict(number=4, position=1, name="Lando Norris", code="NOR", team="McLaren")])
    paths = [row(-1, x=80, y=12), row(-2, x=12, y=33), row(-1, x=81, y=11), row(-5, x=0, y=0, z=0),
             row(2, x=91, y=6), row(-1, x=8, y=8) | {"session_key": 19}, row(-3, x=None, y=25)]
    data = [row(-1, speed=275, n_gear=7, throttle=99, brake=0, rpm=11000, drs=10),
            row(-2, speed=0, n_gear=0, throttle=123, brake=100, rpm=-1)]
    return dict(board=board, source=source), outline, paths, data


def test_reject_broken_lap_and_expire_cached_measurements():
    now = 1800000000
    timing, outline, *_ = samples(now)
    ref = timing["source"]["references"][0]
    assert stream._outline(outline, 17, ref)
    assert not stream._outline(outline[:140] + outline[152:], 17, ref)
    assert not stream._outline(outline, 23, ref)
    outline[132]["x"] = 45000
    assert not stream._outline(outline, 17, ref)
    assert stream._public({"frame": dict(status="live", updated=now*1000)}, now+19)["status"] == "stale"


@pytest.mark.asyncio
async def test_track_is_shared_bounded_and_never_crosses_sessions(api_client, monkeypatch):
    now = int(time.time())
    timing, outline, paths, readings = samples(now)
    monkeypatch.setattr(stream, "current_timing", AsyncMock(return_value=timing["board"]))

    async def reset():
        async with db.transaction() as conn:
            await conn.execute("UPDATE live_timing_cache SET payload=?", (json.dumps(timing),))
            await conn.execute("UPDATE live_telemetry_cache SET refresh_at=0")

    async def get(path, status_sink, session_key, **params):
        assert session_key == 17 and "date>" in params
        if not paths:
            status_sink["http_status"] = 403
            return None
        if "driver_number" in params:
            assert params["driver_number"] == 4 and "date<" in params
            return outline
        return paths if path == "location" else readings

    provider = AsyncMock(side_effect=get)
    monkeypatch.setattr(stream, "_openf1_get", provider)
    await reset()
    url = "/api/v1/live-telemetry"
    response = await api_client.get(url)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    frame = response.json()
    assert frame["status"] == "live" and len(frame["track"]) == 361 and "source" not in frame
    car, = frame["drivers"]
    assert car["path"] == [[(now-2)*1000, 12, 33], [(now-1)*1000, 81, 11]]
    assert car["data"][0][1:] == [0, 0, None, None, 100, None]
    assert car["data"][1][1:] == [275, 7, 11000, 99, 0, 10]
    assert car["color"] == "F89014"
    assert (await stream.current_telemetry())["drivers"] == [car] and provider.await_count == 3
    await reset()
    paths.clear()
    frame = await stream.current_telemetry()
    assert frame["status"] == "stale" and frame["drivers"] == [car] and provider.await_count == 5
    timing["board"]["session"]["start"] += 30
    await reset()
    frame = await stream.current_telemetry()
    assert not frame["track"] and not frame["drivers"][0]["data"] and frame["reason"] == "access"
    timing["board"]["status"] = "finished"
    assert not (await stream.current_telemetry())["drivers"]
    timing["board"].update(status="live")
    timing["board"]["session"]["end"] = now - 1
    assert (await stream.current_telemetry())["status"] == "finished"


@pytest.mark.asyncio
async def test_missing_lap_retries_with_a_different_car_without_interrupting_readings(monkeypatch):
    now = 1800000000
    timing, outline, paths, data = samples(now)
    source = timing["source"]
    source["references"].insert(0, [90, 16, now-100])
    fetched = []

    async def get(path, **params):
        if "driver_number" in params:
            fetched.append(params["driver_number"])
            return [] if params["driver_number"] == 16 else outline
        return data if path == "car_data" else paths

    monkeypatch.setattr(stream, "_openf1_get", get)
    first = await stream._refresh(timing["board"], source, {}, now)
    assert not first["frame"]["track"] and first["frame"]["drivers"][0]["data"]
    second = await stream._refresh(timing["board"], source, first, now+4)
    assert fetched == [16]
    third = await stream._refresh(timing["board"], source, second, now+31)
    assert third["frame"]["track"] and fetched == [16, 4]
    assert stream._public(third, now+31)["status"] == "stale"


@pytest.mark.asyncio
async def test_reference_from_completed_laps_only(monkeypatch):
    now = 1800000000
    timing, *_ = samples(now)
    laps = [dict(session_key=17, driver_number=4, lap_number=i, lap_duration=duration,
                 date_start=stream._iso(now-start), is_pit_out_lap=pit)
            for i, (start, duration, pit) in enumerate([(120, 80, True), (100, 91, False), (20, 85, False)], 1)]
    source = dict(key=17, roster=timing["source"]["roster"], checked=now)
    monkeypatch.setattr(live_timing, "_openf1_get", AsyncMock(side_effect=lambda path, **kw: laps if path=="laps" else []))
    _, result = await live_timing._fetch(timing["board"]["session"], timing["board"], source, now)
    assert result["references"] == [(91, 4, now-100)]
