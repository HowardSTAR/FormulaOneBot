"""Reviewed F1/FIA timetables plus validated OpenF1 revisions on the shared data volume."""
import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo
from tempfile import NamedTemporaryFile

import aiohttp
import httpx

from app.services.source_budget import budgeted_get

log = logging.getLogger(__name__)
DIRECTORY = Path(__file__).resolve().parents[1] / "calendars"
PUBLISHED = tuple(sorted(int(p.stem) for p in DIRECTORY.glob("[0-9][0-9][0-9][0-9].json")))
KINDS = {
    "Practice 1": "practice1", "Practice 2": "practice2", "Practice 3": "practice3",
    "Sprint Qualifying": "sprint_quali", "Sprint": "sprint", "Qualifying": "quali", "Race": "race",
}


def latest_year(year):
    return year + 1 if year + 1 in PUBLISHED else year


@lru_cache(maxsize=8)
def official(year):
    if year not in PUBLISHED:
        raise ValueError("No reviewed calendar")
    return json.loads((DIRECTORY / f"{year}.json").read_text(encoding="utf-8"))


def snapshot_path(year):
    from app.db import db
    return db.db_path.parent / f"calendar-{year}.json"


def calendar(year):
    seed = official(year)
    try:
        stored = json.loads(snapshot_path(year).read_text(encoding="utf-8"))
        if stored["version"] == seed["version"] and stored["season"] == year:
            # Keep GP revisions when upgrading a snapshot written before testing support.
            if "testing" in seed:
                stored.setdefault("testing", seed["testing"])
            return stored
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError):
        log.exception("Unreadable calendar for %s, using reviewed timetable", year)
    return seed


def sessions(event):
    return [{"name": name, "utc_iso": start} for name, start in event["sessions"].items()
            if name not in event.get("cancelled", ())]


def testing_days(data):
    """Notification-only dates. Negative IDs never enter the GP calendar or its watermarks."""
    testing = data.get("testing")
    if not testing:
        return []
    return [
        dict(round=-day["day"], testing_day=day["day"], is_testing=True,
             event_name=f"Day {day['day']}", location=testing["location"],
             meeting_key=testing["meeting_key"], session_key=day["session_key"],
             race_start_utc=day["date_start"], race_end_utc=day["date_end"],
             is_cancelled=day.get("is_cancelled", False))
        for day in testing["days"]
    ]


def _update_testing(testing, rows, year):
    # OpenF1 can replace the provisional session keys. Match by meeting and day.
    zone = ZoneInfo(testing["timezone"])
    days = []
    for old in testing["days"]:
        matches = [r for r in rows if r.get("meeting_key") == testing["meeting_key"]
                   and r.get("session_name") == f"Day {old['day']}" and r.get("year") == year]
        days.append(old)
        if len(matches) != 1:
            continue
        row = matches[0]
        if row.get("is_cancelled") is True:
            days[-1] = {**old, "is_cancelled": True}
            continue
        try:
            start = datetime.fromisoformat(row["date_start"])
            end = datetime.fromisoformat(row["date_end"])
            key = row["session_key"]
            if (row.get("is_cancelled") is not False or type(key) is not int or key <= 0
                    or not start.tzinfo or not end.tzinfo or end <= start
                    or start.astimezone(zone).date() != datetime.fromisoformat(old["date_start"]).astimezone(zone).date()
                    or end.astimezone(zone).date() != start.astimezone(zone).date()):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        days[-1] = dict(day=old["day"], session_key=key, date_start=start.astimezone(timezone.utc).isoformat(),
                        date_end=end.astimezone(timezone.utc).isoformat())
    if len({day["session_key"] for day in days}) != len(days):
        return testing
    return {**testing, "days": days}


def races(data):
    result = []
    for event in data["events"]:
        race = {k: event[k] for k in ("round", "event_name", "country", "location", "meeting_key")}
        cancelled = event.get("cancelled", ())
        for name, kind in KINDS.items():
            race[f"{kind}_start_utc"] = None if name in cancelled else event["sessions"].get(name)
            if name in cancelled:
                race[f"{kind.replace('quali', 'qualifying')}_status"] = "cancelled"
        race.update(date=event["sessions"]["Race"][:10], is_cancelled="Race" in cancelled,
                    is_sprint_weekend="Sprint" in event["sessions"],
                    available_practice_sessions=[i for i in (1, 2, 3) if race[f"practice{i}_start_utc"]],
                    first_session_start_utc=min((s["utc_iso"] for s in sessions(event)), default=None))
        result.append(race)
    return result


def details(year, number):
    event = next((e for e in calendar(year)["events"] if e["round"] == number), None)
    if not event:
        return None
    return dict(season=year, round=number, event_name=event["event_name"], official_name=event["event_name"],
                country=event["country"], location=event["location"], is_cancelled="Race" in event.get("cancelled", ()),
                event_format="sprint_qualifying" if "Sprint" in event["sessions"] else "conventional",
                sessions=sessions(event))


def reconcile(previous, rows, now):
    """Match a whole season by stable meeting and session, never by list position."""
    year = previous["season"]
    source = {}
    if not isinstance(rows, list) or not rows:
        raise ValueError("Empty calendar")
    for row in rows:
        if row["session_name"] not in KINDS:
            continue  # Testing has its own schedule and no championship round.
        key = (row["meeting_key"], row["session_name"])
        if key in source or row["year"] != year or type(row["is_cancelled"]) is not bool:
            raise ValueError("Duplicate or invalid session")
        source[key] = row

    events = []
    for base, old in zip(official(year)["events"], previous["events"], strict=True):
        times = {}
        cancelled = []
        for name, planned in base["sessions"].items():
            row = source.pop((base["meeting_key"], name))
            raw_start = row.get("date_start")
            if row["is_cancelled"] and raw_start is None:
                raw_start = old["sessions"][name]
            dt = datetime.fromisoformat(raw_start)
            if dt.tzinfo is None or dt.year != year:
                raise ValueError("Missing timezone or wrong season")
            start = dt.astimezone(timezone.utc).isoformat()
            rejected = start == base.get("rejected_starts", {}).get(name)
            changed = not rejected and start != old["sessions"][name]
            if changed or row["is_cancelled"] != (name in old.get("cancelled", ())):
                log.warning("Calendar discrepancy %s R%s %s FIA=%s OpenF1=%s cancelled=%s",
                            year, base["round"], name, planned, start, row["is_cancelled"])
            # Reviewed DST errors must not overwrite official times or a later correction.
            if rejected:
                start = old["sessions"][name]
            if row["is_cancelled"]:
                cancelled.append(name)
            times[name] = start
        active = [value for name, value in times.items() if name not in cancelled]
        if active != sorted(set(active)) or (events and events[-1]["sessions"]["Race"] >= times["Race"]):
            raise ValueError("Invalid session order")
        events.append({**base, "sessions": times, "cancelled": cancelled})
    if source:
        raise ValueError("Unexpected sessions")
    updated = {**previous, "events": events, "synced_at": now.isoformat()}
    if previous.get("testing"):
        updated["testing"] = _update_testing(previous["testing"], rows, year)
    return updated


def publish(data):
    path = snapshot_path(data["season"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        try:
            json.dump(data, tmp, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


async def sync_year(http, year, now):
    previous = await asyncio.to_thread(calendar, year)
    last = datetime.fromisoformat(previous.get("synced_at", previous["verified"])).replace(tzinfo=timezone.utc)
    age = (now - last).total_seconds() / 3600
    try:
        async with budgeted_get(http, "https://api.openf1.org/v1/sessions", params={"year": year}) as response:
            response.raise_for_status()
            updated = reconcile(previous, await response.json(), now)
    except (aiohttp.ClientError, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, IndexError) as exc:
        log.warning("Calendar %s unchanged age=%.1fh error=%s status=%s", year, age,
                    type(exc).__name__, getattr(exc, "status", None))
        return False

    from app.services.schedule_changes import announce, observe
    # Establish the old revision even on the first worker run.
    await observe(year, races(previous) + testing_days(previous), now)
    await asyncio.to_thread(publish, updated)
    schedule = races(updated) + testing_days(updated)
    snapshots = await observe(year, schedule, now)
    if year > now.year:
        await announce(year, schedule, snapshots, now)
    log.info("Calendar synced season=%s previous_age=%.1fh rounds=%s", year, age, len(updated["events"]))
    return True


async def sync_calendars():
    now = datetime.now(timezone.utc)
    failed = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
        for year in PUBLISHED:
            if now.year <= year <= now.year + 1 and not await sync_year(http, year, now):
                failed.append(year)
    if failed:
        # run_tracked records exceptions in runtime_jobs. The next interval retries.
        raise RuntimeError(f"Calendar refresh failed for {failed}")
