"""One current session, shared by iOS, the website, Telegram and the push worker."""
import asyncio
import json
import logging
import math
import re
import time
from datetime import datetime, timezone

from app.db import db
from app.f1_data import _openf1_get
from app.services.reminder_status import parse_utc
from app.services.session_alerts import session_timeline

logger = logging.getLogger(__name__)
NAMES = {
    "practice1": {"practice 1"}, "practice2": {"practice 2"}, "practice3": {"practice 3"},
    "quali": {"qualifying"}, "sprint_quali": {"sprint qualifying", "sprint shootout"},
    "sprint": {"sprint", "sprint race"}, "race": {"race"},
}
POLL = 12
FRESH = 90


def session_id(clock):
    return f"{clock['season']}.{clock['round']}.{clock['kind']}"


def same_start(left, right):
    return bool(left and right and session_id(left) == session_id(right) and left["start"] == right["start"])


def _stamp(value):
    dt = parse_utc(value)
    return dt.timestamp() if dt else 0


def _number(value, maximum=999):
    return type(value) is int and 0 < value <= maximum


def _seconds(value):
    return type(value) in (float, int) and math.isfinite(value) and 0 < value < 86400


def _gap(value):
    if type(value) in (float, int) and math.isfinite(value) and 0 <= value < 86400:
        return f"+{value:.3f}"
    if isinstance(value, str) and re.fullmatch(r"\+\d{1,3} LAPS?", value):
        return value
    return None


def _matching(rows, key):
    return (r for r in rows or [] if isinstance(r, dict) and r.get("session_key") == key)


def _latest(rows, key, now, field):
    latest = {}
    for row in _matching(rows, key):
        driver = row.get("driver_number")
        stamp = _stamp(row.get("date"))
        if not _number(driver) or not 0 < stamp <= now + 5 or field not in row:
            continue
        if driver not in latest or stamp >= latest[driver][0]:
            latest[driver] = stamp, row
    return latest


def build_board(clock, key, now, drivers, positions, laps, intervals, control):
    """Use provider positions as-is. Lap times never determine the race order."""
    roster = {r["driver_number"]: r for r in _matching(drivers, key) if _number(r.get("driver_number"))}
    order = _latest(positions, key, now, "position")
    gaps = _latest(intervals, key, now, "gap_to_leader")
    best, last, lap_counts = {}, {}, {}
    stamp = 0
    for row in _matching(laps, key):
        number, lap = row.get("driver_number"), row.get("lap_number")
        start, duration = _stamp(row.get("date_start")), row.get("lap_duration")
        if not _number(number) or not _number(lap) or not 0 < start <= now + 5:
            continue
        lap_counts[number] = max(lap, lap_counts.get(number, 0))
        stamp = max(stamp, start)
        if not _seconds(duration) or start + duration > now + 5:
            continue
        stamp = max(stamp, start + duration)
        if lap >= last.get(number, (0,))[0]:
            last[number] = (lap, duration)
        if not row.get("is_pit_out_lap"):
            best[number] = min(best.get(number, duration), duration)
    rows, occupied = [], set()
    for number, (at, row) in sorted(order.items(), key=lambda pair: -pair[1][0]):
        pos = row["position"]
        if not _number(pos, 50) or pos in occupied:
            continue
        occupied.add(pos)
        driver = roster.get(number, {})
        code = str(driver.get("name_acronym") or "").upper()
        if not re.fullmatch("[A-Z]{3}", code):
            code = f"#{number}"
        gap_time, gap = gaps.get(number, (0, {}))
        stamp = max(stamp, gap_time, at)
        show_gap = pos > 1 and gap_time >= max(now - 45, at - 5)
        rows.append(dict(position=pos, number=number, code=code,
                         name=str(driver.get("full_name") or code)[:80],
                         team=str(driver.get("team_name") or "")[:64],
                         lap=lap_counts.get(number), best=best.get(number),
                         last=last.get(number, (0, None))[1],
                         gap=_gap(gap.get("gap_to_leader")) if show_gap else None,
                         interval=_gap(gap.get("interval")) if show_gap else None))
    rows.sort(key=lambda r: r["position"])
    flag = None
    racing = clock["kind"] in {"race", "sprint"}
    for message in sorted(_matching(control, key), key=lambda r: _stamp(r.get("date")), reverse=True):
        at = _stamp(message.get("date"))
        if not 0 < at <= now + 5 or message.get("scope") not in (None, "Track"):
            continue
        if message.get("flag") in {"RED", "GREEN", "YELLOW", "DOUBLE YELLOW", "CHEQUERED"}:
            flag = message["flag"]
            break
    if flag == "CHEQUERED" and racing:
        status = "finished"
    elif not rows:
        status = "waiting"
    else:
        status = "live" if stamp >= now - FRESH else "stale"
    leader = next((r for r in rows if r["position"] == 1), {})
    return {"session": clock, "status": status, "flag": flag, "drivers": rows,
            "lap": leader.get("lap") if racing else None,
            "updated": min(now, int(stamp)) if stamp else None}


def _fallback(old, clock, reason):
    if same_start(old.get("session"), clock) and old.get("drivers"):
        return dict(old, session=clock, status="stale", reason=reason)
    return {"session": clock, "status": "unavailable", "reason": reason, "drivers": []}


async def _fetch(clock, old, source, now):
    if not same_start(old.get("session"), clock):
        source = {}
    elif old.get("status") == "finished":
        return dict(old, session=clock), source
    errors = {}

    async def get(path, **params):
        status = {}
        data = await _openf1_get(path, status_sink=status, **params)
        if not isinstance(data, list):
            errors[path] = status.get("http_status")
            return []
        return data

    def reason():
        return "access" if any(v in (401, 403) for v in errors.values()) else "provider"

    if not source.get("key"):
        candidates = await get("sessions", session_key="latest")
        for session in candidates:
            if not isinstance(session, dict) or not _number(session.get("session_key"), 10**9):
                continue
            if (session.get("is_cancelled") or str(session.get("session_name")).lower() not in NAMES[clock["kind"]]
                    or abs(_stamp(session.get("date_start")) - clock["start"]) > 6 * 3600):
                continue
            source = {"key": session["session_key"]}
            break
        if not source:
            if errors:
                return _fallback(old, clock, reason()), {}
            return {"session": clock, "status": "waiting", "drivers": []}, {}
    key = source["key"]
    if not source.get("roster") or now - source["checked"] > 600:
        roster = await get("drivers", session_key=key)
        if roster:
            source.update(roster=roster, checked=now)
    if errors.get("drivers") in (401, 403, 429):
        return _fallback(old, clock, reason()), source
    calls = [get(path, session_key=key) for path in ("position", "laps", "race_control")]
    if clock["kind"] in {"race", "sprint"}:
        since = datetime.fromtimestamp(now - 65, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        calls.append(get("intervals", session_key=key, **{"date>": since}))
    positions, laps, control, *gaps = await asyncio.gather(*calls)
    if "position" in errors:
        return _fallback(old, clock, reason()), source
    # Keep a time window for one complete flying lap in the same coordinate
    # system as /location. This stays in the server cache, outside the board.
    candidates = []
    for lap in _matching(laps, key):
        length, driver = lap.get("lap_duration"), lap.get("driver_number")
        start = _stamp(lap.get("date_start"))
        if (_number(driver) and _seconds(length) and 35 <= length <= 240 and not lap.get("is_pit_out_lap")
                and start > 0 and start + length <= now):
            candidates.append((length, driver, start))
    if candidates:
        # A driver's GPS feed can have gaps even when the lap time is valid.
        references = {}
        for lap in sorted(candidates):
            references.setdefault(lap[1], lap)
        source["references"] = list(references.values())[:6]
    board = build_board(clock, key, now, source.get("roster"), positions, laps, gaps[0] if gaps else [], control)
    if not board["drivers"] and old.get("drivers") and board["status"] != "finished":
        return _fallback(old, clock, reason()), source
    return board, source


async def refresh(previous, now):
    timeline = await session_timeline()
    old = previous.get("board", {})
    if not timeline["available"]:
        return {"board": _fallback(old, old.get("session"), "schedule")}, 30
    sessions = [s for s in timeline["sessions"] if s["round"] > 0 and s["end"] > now]
    active = [s for s in sessions if s["start"] <= now or s["confirmed_live"]]
    if not active:
        upcoming = sessions[0] if sessions else None
        delay = min(60, max(1, upcoming["start"] - now)) if upcoming else 60
        return {"board": {"status": "scheduled" if upcoming else "idle",
                          "session": upcoming, "drivers": []}}, delay
    clock = max(active, key=lambda s: s["start"])
    board, source = await _fetch(clock, old, previous.get("source", {}), now)
    delay = 60 if board.get("reason") == "access" or board["status"] == "finished" else POLL
    return {"board": board, "source": source}, delay


async def current_timing():
    """Lease expires on crash. Never hold a PostgreSQL connection across OpenF1 calls."""
    now = time.time()
    async with db.session(timeout=5) as conn:
        row = await (await conn.execute("SELECT payload,refresh_at,lease_until FROM live_timing_cache WHERE id=1")).fetchone()
        previous = json.loads(row["payload"])
        board = previous.get("board", {"status": "waiting", "session": None, "drivers": []})
        if board["status"] == "live" and now - board["updated"] > FRESH:
            board = dict(board, status="stale")
        if row["refresh_at"] > now:
            return board
        lease = now + 24
        if row["lease_until"] > now or not (await conn.execute(
                "UPDATE live_timing_cache SET lease_until=? WHERE id=1 AND lease_until<=? AND refresh_at<=?",
                (lease, now, now))).rowcount:
            return board
        await conn.commit()
    try:
        async with asyncio.timeout(18):
            result, delay = await refresh(previous, int(now))
    except Exception as exc:
        logger.warning("Live timing refresh unavailable (%s)", type(exc).__name__)
        result, delay = {"board": _fallback(board, board.get("session"), "provider")}, 25
    async with db.session(timeout=5) as conn:
        await conn.execute("UPDATE live_timing_cache SET payload=?,refresh_at=?,lease_until=0 WHERE id=1 AND lease_until=?",
                           (json.dumps(result, allow_nan=False), now + delay, lease))
        await conn.commit()
    return result["board"]
