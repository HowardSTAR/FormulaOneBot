"""Public read models prepared by the existing worker on the shared data volume.

Only the worker writes these files. The HTTP process can keep serving the last
confirmed publication while source caches expire or a replacement is in flight.
No account, vote, scoring, notification or delivery decision uses a snapshot.
"""
import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from itertools import zip_longest
from typing import Awaitable, Callable

from app import f1_data as data
from app.db import db
from app.services import cache_codec, published_calendar, source_budget
from app.services.classification import finite_number, publishable_results, qualifying_order_confirmed
from app.services.reminder_status import parse_utc, session_phase, with_published_finish

log = logging.getLogger(__name__)
HOUR = 3600
DAY = HOUR * 24
INTERVAL = 120
_retry_after = {}


def _key(season, kind, identifier):
    return f"public-stats:v1:{season}:{kind}:{identifier}"


def _path(key):
    # No client-provided identifier is ever interpreted as a filesystem path.
    return db.data_dir / "public-stats" / hashlib.sha256(key.encode()).hexdigest()


def _read(key):
    try:
        return cache_codec.unpack(key, _path(key).read_bytes())[1]
    except FileNotFoundError:
        return None
    except Exception:
        log.warning("Unreadable public statistics snapshot %s", _path(key).name)
        return None


async def read(season, kind, identifier=""):
    record = await asyncio.to_thread(_read, _key(season, kind, identifier))
    return record[2] if record is not None else None


async def schedule_for_display(season, loader):
    # Reviewed schedules are already published atomically. Their revisions,
    # especially cancellations, must never be obscured by an older snapshot.
    if season not in published_calendar.PUBLISHED:
        schedule = await read(season, "schedule")
        if schedule:
            return schedule
    return await loader(season)


async def read_rounds(season, rounds, include_qualifying):
    """One off-loop read per graph, with cold rounds still fetched in calendar order."""
    def available():
        kinds = ("race", "quali") if include_qualifying else ("race",)
        return {(number, kind): record[2] for number in rounds for kind in kinds
                if (record := _read(_key(season, kind, number)))}
    return await asyncio.to_thread(available)


def _write(key, value, version, ttl):
    now = time.time()
    payload = cache_codec.pack(key, (now, version, value), now + ttl)
    path = _path(key)
    path.parent.mkdir(exist_ok=True, parents=True)
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_bytes(payload)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


async def driver_profile(season, identifier, code):
    if identifier and len(identifier) > 3:
        return await read(season, "driver", identifier)
    # Favorites and numeric OpenF1 identities sometimes only supply a code.
    roster = await read(season, "drivers")
    if roster is not None:
        matches = roster.loc[roster["driverCode"] == (code or identifier).upper(), "driverId"]
        if len(matches) == 1:
            identifier = matches.iloc[0]
    return await read(season, "driver", identifier)


@dataclass(frozen=True)
class Entry:
    season: int
    kind: str
    identifier: str | int
    source: Callable[[], Awaitable]
    interval: int
    version: tuple | None = None

    @property
    def key(self):
        return _key(self.season, self.kind, self.identifier)

    def valid(self, value, previous):
        if self.kind == "schedule":
            return bool(value) and (not previous or len(value) >= len(previous))
        if self.kind in ("drivers", "constructors"):
            column = "driverId" if self.kind == "drivers" else "constructorId"
            if value is None or value.empty or column not in value or not value[column].is_unique:
                return False
            if previous is not None and (len(value) < len(previous) or
                    value.attrs.get("round", 0) < previous.attrs.get("round", 0)):
                return False
            return (all(isinstance(item, str) and item for item in value[column])
                    and all(finite_number(item) is not None for item in value["points"]))
        if self.kind in ("driver", "constructor"):
            if not value or value.get("season") != self.season or value.get(self.kind + "Id") != self.identifier:
                return False
            stats = value.get("season_stats") or {}
            if not stats:
                return False
            if self.version and self.version[0] and stats.get("points") != self.version[1]:
                return False
            if previous:
                old = previous["season_stats"]
                if stats.get("grand_prix_races", 0) < old.get("grand_prix_races", 0):
                    return False
                if previous.get("career_stats", {}).get("available") and not value.get("career_stats", {}).get("available"):
                    return False
                if previous.get("drivers") and not value.get("drivers"):
                    return False
                if old.get("sprint_points") is not None and stats.get("sprint_points") is None:
                    return False
            return True
        if self.kind.startswith("history-"):
            return bool(value) and (not previous or len(value) >= len(previous))
        if self.kind in ("race", "sprint"):
            return publishable_results(value)
        if self.kind == "quali":
            if not value or value[0] != self.identifier:
                return False
            value = value[1]
        return bool(value) and len(value) >= 10 and qualifying_order_confirmed(value)


def _due(entries, limit):
    now = time.time()
    selected = []
    for entry in entries:
        if _retry_after.get(entry.key, 0) > now:
            continue
        record = _read(entry.key)
        if record and now - record[0] < entry.interval and record[1] == entry.version:
            continue
        selected.append((entry, record[2] if record else None))
        if len(selected) == limit:
            break
    return selected


async def _refresh(entries, limit):
    for entry, previous in await asyncio.to_thread(_due, entries, limit):
        try:
            async with asyncio.timeout(45):
                value = await entry.source()
            if entry.valid(value, previous):
                await asyncio.to_thread(_write, entry.key, value, entry.version,
                                        max(3 * DAY, entry.interval * 3))
                _retry_after.pop(entry.key, None)
                continue
        except Exception as exc:
            log.warning("Statistics refresh failed for %s (%s)", entry.key, type(exc).__name__)
        # A broken source must not starve the other profiles in the next batch.
        _retry_after[entry.key] = time.time() + 15 * 60


def _profiles(season, drivers, constructors, interval):
    rows = (frame.to_dict("records") if frame is not None else [] for frame in (drivers, constructors))
    for driver, team in zip_longest(*rows):
        if driver:
            identifier = driver["driverId"]
            yield Entry(season, "driver", identifier,
                        partial(data.get_driver_details_async, identifier, season, driver.get("driverCode")),
                        interval, (drivers.attrs.get("round"), driver.get("points")))
        if team:
            identifier = team["constructorId"]
            yield Entry(season, "constructor", identifier,
                        partial(data.get_constructor_details_async, identifier, season),
                        interval, (constructors.attrs.get("round"), team.get("points")))


def _sessions(season, schedule, now):
    # Each classification is shared by the results screens and all comparisons.
    for event in reversed(schedule or []):
        number = event.get("round")
        if not number or event.get("is_cancelled") or event.get("is_testing"):
            continue
        sources = {
            "race": partial(data.get_race_results_async, season, number),
            "quali": partial(data.get_quali_for_round_async, season, number, limit=100),
            "sprint": partial(data.get_sprint_results_async, season, number),
            "sprint_quali": partial(data.get_sprint_quali_results_async, season, number, limit=100),
        }
        for practice in (1, 2, 3):
            sources[f"practice{practice}"] = partial(data.get_practice_results_async, season, number, practice, limit=100)
        for kind, source in sources.items():
            if session_phase(event, kind, now)[0] != "finished":
                continue
            start = parse_utc(event[f"{kind}_start_utc"])
            interval = 15 * 60 if (now - start).days < 1 else (DAY if season == now.year else 7 * DAY)
            yield Entry(season, kind, number, source, interval)


async def refresh(season=None):
    """Bound cold-start work and retries. The scheduler coalesces overlapping runs."""
    from app.services.standings_history import load_history_year

    now = datetime.now(timezone.utc)
    year = season or now.year
    if "api.jolpi.ca" in await asyncio.to_thread(source_budget.cooldowns, db.data_dir):
        return
    grids, profiles, sessions = [], [], []
    for current in (year, year - 1):
        for kind, loader in (("drivers", data.get_driver_standings_async),
                             ("constructors", data.get_constructor_standings_async)):
            grids.append(Entry(current, kind, "", partial(loader, current, None),
                               HOUR if current == year else DAY))
    # Keep one upstream request group at a time. Individual loaders already use
    # the shared provider rate budget and may parallelize independent sources.
    async with asyncio.timeout(110):
        await _refresh(grids, len(grids))
        for current in (year, year - 1):
            drivers = await read(current, "drivers")
            constructors = await read(current, "constructors")
            profiles.extend(_profiles(current, drivers, constructors, 12 * HOUR if current == year else 3 * DAY))
            try:
                if current not in published_calendar.PUBLISHED:
                    await _refresh([Entry(current, "schedule", "",
                                          partial(data.get_season_schedule_short_async, current), 2 * HOUR)], 1)
                    schedule = await read(current, "schedule")
                else:
                    schedule = await data.get_season_schedule_short_async(current)
                schedule = [await with_published_finish(event, current, now) for event in schedule or []]
                sessions.extend(_sessions(current, schedule, now))
            except Exception:
                log.exception("No schedule for statistics refresh in %s", current)
        history = [Entry(y, f"history-{kind}", "", partial(load_history_year, kind, y),
                         HOUR if y == year else 7 * DAY)
                   for y in range(year, max(year - 10, 1949), -1)
                   for kind in ("drivers", "constructors") if kind == "drivers" or y >= 1958]
        await _refresh(history, 4)
        await _refresh(sessions, 6)
        await _refresh(profiles, 4)
