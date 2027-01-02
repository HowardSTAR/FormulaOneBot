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
INTERVAL = 60
ARCHIVE_INTERVAL = 120
_retry_after = {}


def _key(season, kind, identifier):
    return f"public-stats:v1:{season}:{kind}:{identifier}"


def _path(key):
    # No client-provided identifier is ever interpreted as a filesystem path.
    return db.data_dir / "public-stats" / hashlib.sha256(key.encode()).hexdigest()


def _read(key, *, retain=False):
    try:
        expires, record = cache_codec.unpack(key, _path(key).read_bytes())
        if retain and expires != float("inf"):
            # Migrate unexpired v1 publications on the worker, preserving their
            # original refresh timestamp. Never revive an invalid signature.
            _publish(key, record, float("inf"))
        return record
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
    await request_season(season)
    return await loader(season)


def archived_sessions(event):
    """None means no timings were recorded. An empty list means withdrawn."""
    starts = []
    withdrawn = False
    now = datetime.now(timezone.utc)
    for name, kind in published_calendar.KINDS.items():
        phase, _ = session_phase(event, kind, now)
        if phase in {"cancelled", "postponed"}:
            withdrawn = True
        elif start := parse_utc(event.get(f"{kind}_start_utc")):
            starts.append((start, name))
    if not starts and not withdrawn:
        return None
    return [{"name": name, "utc_iso": start.isoformat()} for start, name in sorted(starts)]


async def read_rounds(season, rounds, include_qualifying):
    """One off-loop read per graph, regardless of selected drivers or teams."""
    def available():
        kinds = ("race", "quali") if include_qualifying else ("race",)
        return {(number, kind): record[2] for number in rounds for kind in kinds
                if (record := _read(_key(season, kind, number)))}
    return await asyncio.to_thread(available)


async def latest_round(season, kind, rounds):
    """Return the actual stage, never relabel an older result as a new one."""
    def find():
        return next((n for n in sorted(rounds, reverse=True) if _read(_key(season, kind, n))), None)
    return await asyncio.to_thread(find)


def _write(key, value, version, ttl=float("inf")):
    # Only public, confirmed statistics have last-known-good retention. The
    # source caches, permission checks and user-specific data keep their TTLs.
    now = time.time()
    _publish(key, (now, version, value), now + ttl)


def _publish(key, record, expires):
    payload = cache_codec.pack(key, record, expires)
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
    if roster is not None and "driverCode" in roster:
        matches = roster.loc[roster["driverCode"] == (code or identifier).upper(), "driverId"]
        if len(matches) == 1:
            identifier = matches.iloc[0]
    return await read(season, "driver", identifier)


async def roster_profile(season, kind, identifier, code=""):
    """Serve the real season row while the biography and career are being built."""
    table = await read(season, kind + "s")
    if table is None:
        return None
    id_key = kind + "Id"
    matches = table.loc[table[id_key] == identifier]
    if (matches.empty and kind == "driver" and len(identifier) <= 3
            and "driverCode" in table and (code or identifier)):
        matches = table.loc[table["driverCode"] == (code or identifier).upper()]
    if len(matches) != 1:
        return None
    row = matches.fillna("").to_dict("records")[0]
    position = finite_number(row.get("position"))
    stats = {"points": finite_number(row.get("points")),
             "position": int(position) if position and position > 0 else None}
    result = {id_key: row[id_key], "season": season, "season_stats": stats,
              "career_stats": {"available": False}, "pending_details": True}
    if kind == "driver":
        result.update(code=row.get("driverCode"), givenName=row.get("givenName"),
                      familyName=row.get("familyName"), permanentNumber=row.get("permanentNumber"))
    else:
        result.update(name=row.get("constructorName"), drivers=[])
    return result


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
            if not value:
                return False
            stages = {event.get("round"): event for event in value if event.get("round")}
            for old in previous or ():
                number = old.get("round")
                if not number or old.get("is_cancelled"):
                    continue
                if number not in stages:
                    return False
                event = stages[number]
                if event.get("is_cancelled") or event.get("is_postponed"):
                    continue
                for kind in published_calendar.KINDS.values():
                    field = f"{kind}_start_utc"
                    if parse_utc(old.get(field)) and not parse_utc(event.get(field)):
                        phase, _ = session_phase(event, kind, datetime.now(timezone.utc))
                        if phase not in {"cancelled", "postponed"}:
                            return False
            return True
        if self.kind in ("drivers", "constructors"):
            column = "driverId" if self.kind == "drivers" else "constructorId"
            if value is None or value.empty or column not in value or not value[column].is_unique:
                return False
            if self.identifier and value.attrs.get("round", self.identifier) != self.identifier:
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
            return bool(value) and (not previous or (
                len(value) >= len(previous) and value[0]["round"] >= previous[0]["round"]))
        if self.kind in ("race", "sprint"):
            return publishable_results(value) and (previous is None or len(value) >= len(previous))
        if self.kind == "quali":
            if not value or value[0] != self.identifier:
                return False
            value = value[1]
            if previous:
                previous = previous[1]
        if previous and (not value or len(value) < len(previous)):
            return False
        return bool(value) and len(value) >= 10 and qualifying_order_confirmed(value)


def _due(entries, limit=None):
    now = time.time()
    selected = []
    for entry in entries:
        if _retry_after.get(entry.key, 0) > now:
            continue
        record = _read(entry.key, retain=True)
        if record and now - record[0] < entry.interval and record[1] == entry.version:
            continue
        selected.append((entry, record[2] if record else None))
        if len(selected) == limit:
            break
    return selected


async def _refresh(entries, limit=None, *, slots=1, until=None, retry_delay=15 * 60):
    """Drain due work with bounded concurrency. Every successful write survives a restart."""
    pending = iter(await asyncio.to_thread(_due, entries, limit))
    loop = asyncio.get_running_loop()

    async def consume():
        for entry, previous in pending:
            if until is not None and loop.time() >= until:
                return False
            if "api.jolpi.ca" in await asyncio.to_thread(source_budget.cooldowns, db.data_dir):
                return False
            try:
                async with asyncio.timeout(45):
                    value = await entry.source()
                if entry.valid(value, previous):
                    await asyncio.to_thread(_write, entry.key, value, entry.version)
                    _retry_after.pop(entry.key, None)
                    continue
                if (previous is None and entry.kind in ("drivers", "constructors")
                        and not entry.identifier and getattr(value, "empty", False)
                        and entry.season == datetime.now(timezone.utc).year):
                    # In January the season roster may not exist yet. Let the
                    # client go straight to its explicitly labelled prior year.
                    await asyncio.to_thread(_write, _key(entry.season, entry.kind, "unpublished"),
                                            value, None, 15 * 60)
            except Exception as exc:
                log.warning("Statistics refresh failed for %s (%s)", entry.key, type(exc).__name__)
            # A broken source must not starve the other profiles in the next batch.
            _retry_after[entry.key] = time.time() + retry_delay
        return True

    return all(await asyncio.gather(*(consume() for _ in range(slots))))


def _interleave(*queues):
    for group in zip_longest(*queues):
        yield from (item for item in group if item is not None)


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


def _index(year, current):
    interval = HOUR if year == current else (DAY if year == current - 1 else 30 * DAY)
    yield Entry(year, "drivers", "", partial(data.get_driver_standings_async, year, None), interval)
    if year >= 1958:
        yield Entry(year, "constructors", "", partial(data.get_constructor_standings_async, year, None), interval)
    if year not in published_calendar.PUBLISHED:
        yield Entry(year, "schedule", "", partial(data.get_season_schedule_short_async, year),
                    2 * HOUR if year >= current - 1 else 30 * DAY)


def _history(years, current):
    from app.services.standings_history import load_history_year
    for year in years:
        for kind in ("drivers", "constructors"):
            if year >= 1958 or kind == "drivers":
                yield Entry(year, f"history-{kind}", "", partial(load_history_year, kind, year),
                            HOUR if year == current else 7 * DAY)


async def _known_table(table):
    return table


async def _season_entries(year, now):
    drivers, constructors = await asyncio.gather(read(year, "drivers"), read(year, "constructors"))
    profiles = list(_profiles(year, drivers, constructors,
                              12 * HOUR if year == now.year else (3 * DAY if year == now.year - 1 else 30 * DAY)))
    try:
        if year in published_calendar.PUBLISHED:
            schedule = await data.get_season_schedule_short_async(year)
        else:
            schedule = await read(year, "schedule")
        schedule = [await with_published_finish(event, year, now) for event in schedule or []]
        sessions = list(_sessions(year, schedule, now))
    except Exception:
        log.exception("No schedule for statistics refresh in %s", year)
        sessions = []
    # Recent sessions first, then the common inputs of every comparison. The
    # driver/team permutations never have to be requested ahead of time.
    main = [item for item in sessions if item.kind in ("race", "quali")]
    extras = [item for item in sessions if item.kind not in ("race", "quali")]
    rounds = []
    for item in main:
        if item.kind != "race":
            continue
        for kind, source, table in (("drivers", data.get_driver_standings_async, drivers),
                                    ("constructors", data.get_constructor_standings_async, constructors)):
            if kind == "constructors" and year < 1958:
                continue
            # The season standings already describe this precise round.
            known = table is not None and table.attrs.get("round") == item.identifier
            loader = partial(_known_table, table) if known else partial(source, year, item.identifier)
            rounds.append(Entry(year, kind, item.identifier, loader,
                                DAY if year == now.year else 30 * DAY))
    return main, profiles, extras, rounds


async def refresh(season=None):
    """Start at boot, keep working while there are gaps, and share the provider budget."""
    now = datetime.now(timezone.utc)
    year = season or now.year
    years = (year, year - 1)
    until = asyncio.get_running_loop().time() + INTERVAL - 5
    if not await _refresh(_interleave(*(_index(y, year) for y in years)), slots=2, until=until):
        return
    active, previous = [await _season_entries(y, now) for y in years]
    history = _history(range(year, max(year - 10, 1949), -1), year)
    # A slow historical source must not consume the whole pass before the first
    # card. Round-specific tables are less urgent than the season standings.
    main, profiles, extras, rounds = [_interleave(a, b) for a, b in zip(active, previous)]
    await _refresh(_interleave(main, profiles, history, extras), slots=2, until=until)
    if asyncio.get_running_loop().time() < until:
        await _refresh(rounds, slots=2, until=until)


def _archive_marker(year, prefix):
    return db.data_dir / "public-stats" / f"{prefix}-{year}"


def _request(year):
    path = _archive_marker(year, "requested")
    path.parent.mkdir(exist_ok=True, parents=True)
    path.touch(exist_ok=True)


async def request_season(season):
    """Prioritize a missing archive year across web processes. Only one marker per year."""
    if isinstance(season, int) and 1950 <= season < datetime.now(timezone.utc).year - 1:
        try:
            await asyncio.to_thread(_request, season)
        except OSError:
            log.warning("Cannot prioritize statistics for %s", season)


def _next_archive(current):
    (db.data_dir / "public-stats").mkdir(exist_ok=True, parents=True)
    def modified(path):
        try:
            return path.stat().st_mtime
        except FileNotFoundError:
            return 0
    years = range(current - 2, 1949, -1)
    # Preserve the sweep across deployments. A requested year takes precedence
    # over untouched years, then the least recently visited year is next.
    def priority(year):
        checked = modified(_archive_marker(year, "checked"))
        requested = modified(_archive_marker(year, "requested"))
        return (requested <= checked, checked)
    return min(years, key=priority)


async def refresh_archive():
    """Progressively prepare the full archive without delaying the home screen."""
    now = datetime.now(timezone.utc)
    current = now.year
    year = await asyncio.to_thread(_next_archive, current)
    until = asyncio.get_running_loop().time() + ARCHIVE_INTERVAL - 50
    if await _refresh(_index(year, current), until=until, retry_delay=6 * HOUR):
        groups = await _season_entries(year, now)
        older = _history(range(current - 10, 1949, -1), current)
        await _refresh(_interleave(older, *groups), until=until, retry_delay=6 * HOUR)
    # Rotate even when a slow archive exhausted the pass. On the next visit
    # successful records are skipped and unavailable ones are still backed off.
    if "api.jolpi.ca" not in await asyncio.to_thread(source_budget.cooldowns, db.data_dir):
        await asyncio.to_thread(_archive_marker(year, "checked").touch)
