"""One bounded stream of OpenF1 samples across all processes and spectators."""
import asyncio
import json
import logging
import math
import re
import time
from datetime import datetime, timezone

from app.db import db
from app.f1_data import _openf1_get
from app.services.live_timing import _matching, _stamp, current_timing, same_start

logger = logging.getLogger(__name__)
POLL = 3
WINDOW = 16
FRESH_MS = 15_000


def _iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _int(value, minimum, maximum):
    if type(value) in (int, float) and minimum <= value <= maximum:
        return round(value)
    return None


def _point(row):
    x, y = (_int(row.get(axis), -1_000_000, 1_000_000) for axis in ("x", "y"))
    if x is None or y is None or (x == y == 0 and row.get("z") == 0):
        return None
    return [x, y]


def _channels(row):
    values = [_int(row.get(field), 0, cap) for field, cap in (
        ("speed", 500), ("n_gear", 8), ("rpm", 25000), ("throttle", 100), ("brake", 100), ("drs", 14))]
    return values if any(v is not None for v in values) else None


def _samples(rows, key, drivers, begin, end, transform):
    # Provider order isn't guaranteed. A later correction at the same timestamp wins.
    by_driver = {number: {} for number in drivers}
    for row in _matching(rows, key):
        number = row.get("driver_number")
        if type(number) is not int or number not in by_driver:
            continue
        stamp = _stamp(row.get("date"))
        if begin <= stamp <= end and (values := transform(row)) is not None:
            by_driver[number][round(stamp * 1000)] = values
    return {n: [[stamp, *values] for stamp, values in sorted(samples.items())] for n, samples in by_driver.items()}


def _outline(rows, key, reference):
    duration, driver, start = reference
    points = _samples(rows, key, [driver], start, start + duration, _point)[driver]
    if (len(points) < 70 or points[0][0] > start*1000 + 1400
            or points[-1][0] < (start+duration)*1000 - 1400):
        return []
    xs, ys = zip(*(p[1:] for p in points))
    span = math.hypot(max(xs)-min(xs), max(ys)-min(ys))
    if not span or any(b[0]-a[0] > 1700 or math.dist(a[1:], b[1:]) > span*.09
                       for a, b in zip(points, points[1:] + points[:1])):
        return []
    return [point[1:] for point in points]


def _empty(session, status, reason=None):
    return dict(session=session, status=status, drivers=[], track=[], reason=reason)


def _public(data, now):
    result = dict(data["frame"], server_time=round(now*1000))
    if result["status"] == "live" and result["server_time"] - result["updated"] > FRESH_MS:
        result["status"] = "stale"
    return result


def current_reading(frame, driver):
    """Pick the same buffered instant as the iOS and web maps."""
    at = frame.get("updated") or frame["server_time"]
    if frame["status"] == "live":
        at = min(at, frame["server_time"] - (frame.get("buffer_ms") or 6000))
    return next((sample for sample in reversed(driver["data"]) if 0 <= at - sample[0] <= 1500), None)


async def _refresh(board, source, previous, now):
    key, clock = source["key"], board["session"]
    frame = previous.get("frame", {})
    errors = []

    async def get(path, **filters):
        status = {}
        rows = await _openf1_get(path, session_key=key, status_sink=status, **filters)
        if not isinstance(rows, list):
            errors.append(status.get("http_status"))
            return []
        return rows

    track = frame.get("track", [])
    references = source.get("references", [])
    attempt = previous.get("attempt", 0)
    retry = previous.get("retry", 0)
    query = {"date>": _iso(now - WINDOW)}
    calls = [get("location", **query), get("car_data", **query)]
    if not track and references and retry <= now:
        reference = references[attempt % len(references)]
        length, driver, start = reference
        calls.append(get("location", driver_number=driver,
                         **{"date>": _iso(start-.1), "date<": _iso(start+length+.1)}))
        retry = now + 30
        attempt += 1
    locations, readings, *lap = await asyncio.gather(*calls)
    if lap:
        track = _outline(lap[0], key, reference)

    numbers = {row["number"] for row in board["drivers"]}
    paths = _samples(locations, key, numbers, now-WINDOW, now+1, _point)
    channels = _samples(readings, key, numbers, now-WINDOW, now+1, _channels)
    colors = {d.get("driver_number"): str(d.get("team_colour", "")) for d in _matching(source.get("roster"), key)}
    prior = {d["number"]: d for d in frame.get("drivers", [])}
    drivers = []
    updated = 0
    for row in board["drivers"]:
        number = row["number"]
        driver = {k: row[k] for k in ("number", "position", "name", "team", "code")}
        color = colors.get(number, "")
        driver["color"] = color if re.fullmatch("[0-9a-fA-F]{6}", color) else None
        for field, samples in (("path", paths[number]), ("data", channels[number])):
            old = prior.get(number, {}).get(field, [])
            if old and (not samples or samples[-1][0] < old[-1][0]):
                samples = old
            driver[field] = samples[-80:]
            if samples:
                updated = max(updated, samples[-1][0])
        drivers.append(driver)
    reason = "access" if any(e in (401, 403) for e in errors) else "provider" if errors else None
    status = "live" if updated else "unavailable" if errors else "waiting"
    if updated and ((updated <= frame.get("updated", 0) and errors) or board["status"] == "stale"):
        status = "stale"
    # Share a stable playout delay. Cache hits or a stalled provider must not
    # rewind the animation to the start of the same block of samples.
    delay = frame.get("buffer_ms")
    if updated and (not delay or updated - frame.get("updated", 0) > FRESH_MS):
        delay = min(12_000, max(6000, round(now*1000) - updated + 4250))
    return dict(key=key, retry=retry, attempt=attempt,
                frame=dict(session=clock, status=status, track=track, drivers=drivers,
                           updated=updated, reason=reason, buffer_ms=delay))


async def current_telemetry():
    board = await current_timing()
    clock = board.get("session")
    now = time.time()
    if clock and clock["end"] <= now:
        return _public({"frame": _empty(clock, "finished")}, now)
    if not clock or not board["drivers"] or board["status"] not in ("live", "stale"):
        return _public({"frame": _empty(clock, board["status"], board.get("reason"))}, now)

    # Recheck the timing lease's session before taking a separate, shorter lease.
    # No database connection is held while waiting for OpenF1.
    async with db.session(timeout=5) as conn:
        row = await (await conn.execute("""SELECT t.payload, t.refresh_at, t.lease_until, b.payload AS timing
            FROM live_telemetry_cache t JOIN live_timing_cache b ON t.id=b.id WHERE t.id=1""")).fetchone()
        timing = json.loads(row["timing"])
        source = timing.get("source", {})
        if not source.get("key") or not same_start(clock, timing.get("board", {}).get("session")):
            return _public({"frame": _empty(clock, "unavailable", board.get("reason"))}, now)
        previous = json.loads(row["payload"])
        same = previous.get("key") == source["key"] and same_start(previous["frame"]["session"], clock)
        if not same:
            previous = {"key": source["key"], "frame": _empty(clock, "waiting")}
        if (same and row["refresh_at"] > now) or row["lease_until"] > now:
            return _public(previous, now)
        lease = now + 12
        if not (await conn.execute("""UPDATE live_telemetry_cache SET lease_until=?
                WHERE id=1 AND lease_until<=? AND refresh_at=?""", (lease, now, row["refresh_at"]))).rowcount:
            return _public(previous, now)
        await conn.commit()

    try:
        async with asyncio.timeout(8):
            result = await _refresh(board, source, previous, now)
    except Exception as exc:
        logger.warning("Telemetry refresh unavailable (%s)", type(exc).__name__)
        result = previous
        result["frame"].update(status="stale" if result["frame"].get("updated") else "unavailable", reason="provider")
    delayed = result["frame"].get("reason") == "access" and result["frame"]["status"] != "live"
    delay = 60 if delayed else POLL
    async with db.session(timeout=5) as conn:
        await conn.execute("""UPDATE live_telemetry_cache SET payload=?,refresh_at=?,lease_until=0
            WHERE id=1 AND lease_until=?""", (json.dumps(result, separators=(",", ":"), allow_nan=False),
                                             now + delay, lease))
        await conn.commit()
    return _public(result, time.time())
