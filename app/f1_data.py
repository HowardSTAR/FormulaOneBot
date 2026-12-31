import asyncio
import functools
import logging
import math
import os
import pathlib
import time
from app.services import cache_codec, published_calendar as calendars
from app.services.classification import confirmed_positions, finite_number, points_confirmed
import hashlib
import re
import ssl
import tempfile
import threading
from collections import OrderedDict
from datetime import date as _date, timezone, timedelta, datetime
from typing import Optional, Any, Callable
from urllib.parse import unquote, urlsplit

import aiohttp
import certifi
import fastf1
import pandas as pd
from fastf1._api import SessionNotAvailableError
from fastf1.ergast import Ergast
from fastf1.exceptions import DataNotLoadedError
from lxml import html as lxml_html
from redis.asyncio import Redis
from app.utils.singleflight import SingleFlight
from app.services.source_budget import CoolingDown, budgeted_get, pace_fastf1

# --- ЛОГИРОВАНИЕ --- #
logger = logging.getLogger(__name__)

# --- НАСТРОЙКА КЭША FASTF1 (Файловый) --- #
_project_root = pathlib.Path(__file__).resolve().parent.parent
_cache_dir = _project_root / "fastf1_cache"
_cache_dir.mkdir(exist_ok=True)
try:
    fastf1.Cache.enable_cache(_cache_dir)
    pace_fastf1(fastf1.Cache)
    logger.info(f"FastF1 cache enabled at: {_cache_dir}")
except Exception as e:
    logger.warning(f"Could not enable FastF1 cache: {e}")

UTC_PLUS_3 = timezone(timedelta(hours=3))

# --- REDIS CLIENT (Глобальный) --- #
_REDIS_CLIENT: Redis | None = None

# --- FALLBACK КЭШ (когда Redis недоступен) --- #
_fallback_cache_dir = _project_root / "f1bot_cache"
_fallback_cache_dir.mkdir(exist_ok=True)
_MEMORY_CACHE: OrderedDict[str, tuple[float, Any]] = OrderedDict()
_MEMORY_CACHE_LIMIT = 128
_MEMORY_CACHE_LOCK = threading.RLock()


def _cache_key(key_prefix: str, func_name: str, args: tuple, kwargs: dict) -> str:
    arg_str = f"{args}_{kwargs}"
    arg_hash = hashlib.md5(arg_str.encode()).hexdigest()
    return f"{key_prefix}:{func_name}:{arg_hash}"


def _memory_cache_get(cache_key: str) -> Any | None:
    with _MEMORY_CACHE_LOCK:
        entry = _MEMORY_CACHE.get(cache_key)
        if entry is not None:
            expires_at, data = entry
            if expires_at > time.time():
                _MEMORY_CACHE.move_to_end(cache_key)
                return data
            _MEMORY_CACHE.pop(cache_key, None)
    return None


def _remember_cache(cache_key: str, expires_at: float, data: Any) -> None:
    with _MEMORY_CACHE_LOCK:
        now = time.time()
        for key, (expires, _) in list(_MEMORY_CACHE.items()):
            if expires <= now:
                _MEMORY_CACHE.pop(key, None)
        _MEMORY_CACHE[cache_key] = (expires_at, data)
        _MEMORY_CACHE.move_to_end(cache_key)
        while len(_MEMORY_CACHE) > _MEMORY_CACHE_LIMIT:
            _MEMORY_CACHE.popitem(last=False)


_CACHE_LIMIT = 256 * 1024 * 1024
_CACHE_PRUNE_AT = 0.0


def _prune_cache():
    global _CACHE_PRUNE_AT
    with _MEMORY_CACHE_LOCK:
        if time.monotonic() < _CACHE_PRUNE_AT:
            return
        _CACHE_PRUNE_AT = time.monotonic() + 300
    # Inspect only fixed-size headers. Never deserialize data during eviction.
    files = []
    for path in _fallback_cache_dir.glob("*.pkl"):
        try:
            if path.is_symlink():
                continue
            stat = path.stat()
            with path.open("rb") as stream:
                header = stream.read(cache_codec.HEADER.size)
            if len(header) == cache_codec.HEADER.size:
                magic, expires = cache_codec.HEADER.unpack(header)
                if magic == cache_codec.MAGIC and expires > time.time():
                    files.append((stat.st_mtime_ns, path, stat.st_size))
                    continue
            path.unlink(missing_ok=True)
        except OSError:
            continue
    size = 0
    for _, path, length in sorted(files, reverse=True):
        if size + length <= _CACHE_LIMIT:
            size += length
        else:
            path.unlink(missing_ok=True)


def _fallback_cache_get(cache_key: str) -> Any | None:
    """Blocking disk fallback; async callers run this outside their event loop."""
    cached = _memory_cache_get(cache_key)
    if cached is not None:
        return cached

    safe_key = hashlib.md5(cache_key.encode()).hexdigest()
    file_path = _fallback_cache_dir / f"{safe_key}.pkl"
    if file_path.exists():
        try:
            with open(file_path, "rb") as f:
                stored = cache_codec.unpack(cache_key, f.read())
            expires_at, data = stored
            if expires_at > time.time():
                _remember_cache(cache_key, expires_at, data)
                return data
        except Exception as e:
            logger.debug(f"Fallback cache read error: {e}")
    return None


def _fallback_cache_set(cache_key: str, data: Any, ttl: int) -> None:
    """Сохраняет в память и в файл."""
    expires_at = time.time() + ttl
    _remember_cache(cache_key, expires_at, data)
    safe_key = hashlib.md5(cache_key.encode()).hexdigest()
    file_path = _fallback_cache_dir / f"{safe_key}.pkl"
    temporary = None
    try:
        # Bot and web can write the same key from separate processes. Readers
        # must see either the previous complete file or the new complete file.
        with tempfile.NamedTemporaryFile(dir=_fallback_cache_dir, prefix=safe_key, suffix=".tmp", delete=False) as f:
            temporary = pathlib.Path(f.name)
            f.write(cache_codec.pack(cache_key, data, expires_at))
        os.replace(temporary, file_path)
        _prune_cache()
    except Exception as e:
        logger.debug(f"Fallback cache write error: {e}")
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as e:
                logger.debug(f"Fallback cache temporary cleanup error: {e}")


def sort_standings_zero_last(df: pd.DataFrame, position_col: str = "position") -> pd.DataFrame:
    """
    Сортирует таблицу зачёта так, что позиции 1, 2, 3, ... идут по порядку,
    а пилоты/команды с 0 очков (позиция 0 или NaN) — в конец списка.
    """
    if df is None or df.empty or position_col not in df.columns:
        return df
    df = df.copy()
    pos = pd.to_numeric(df[position_col], errors="coerce")
    # 0 и NaN в конец: задаём ключ сортировки (0/NaN -> большое число)
    sort_key = pos.fillna(999).replace(0, 999)
    df["_sort_key"] = sort_key
    df = df.sort_values("_sort_key").drop(columns=["_sort_key"])
    return df


async def init_redis_cache(redis_url: str):
    """Инициализация Redis клиента для кэширования данных."""
    global _REDIS_CLIENT
    await close_redis_cache()
    try:
        _REDIS_CLIENT = Redis.from_url(redis_url)
        await _REDIS_CLIENT.ping()
        logger.info("Redis cache initialized successfully.")
    except Exception as e:
        logger.warning(f"Redis unavailable, using file cache: {e}")
        await close_redis_cache()


async def close_redis_cache():
    """Release the pool on shutdown or failed initialization without flushing data."""
    global _REDIS_CLIENT
    client, _REDIS_CLIENT = _REDIS_CLIENT, None
    if client is not None:
        try:
            await client.aclose()
        except Exception as e:
            logger.debug(f"Redis CLOSE error: {e}")


QUALI_CACHE_TTL = 14 * 24 * 3600  # 14 дней — до следующей квалификации с запасом
QUALI_CACHE_KEY = "f1bot:quali_results_v2"  # v2: с поддержкой lap_duration (секунды) из OpenF1


async def get_cached_quali_results(season: int) -> dict | None:
    """Сохраняемые результаты последней квалификации (до следующей квалы)."""
    import json
    key = f"{QUALI_CACHE_KEY}:{season}"
    if _REDIS_CLIENT is not None:
        try:
            raw = await _REDIS_CLIENT.get(key)
            if raw:
                return json.loads(raw)
        except Exception as e:
            logger.debug(f"Redis quali cache read: {e}")
    try:
        path = _fallback_cache_dir / f"quali_results_v2_{season}.json"
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        logger.debug(f"File quali cache read: {e}")
    return None


async def set_cached_quali_results(season: int, payload: dict) -> None:
    """Сохранить результаты квалификации до следующей квалы."""
    import json
    key = f"{QUALI_CACHE_KEY}:{season}"
    raw = json.dumps(payload, ensure_ascii=False)
    if _REDIS_CLIENT is not None:
        try:
            await _REDIS_CLIENT.setex(key, QUALI_CACHE_TTL, raw)
        except Exception as e:
            logger.debug(f"Redis quali cache write: {e}")
    try:
        path = _fallback_cache_dir / f"quali_results_v2_{season}.json"
        with open(path, "w", encoding="utf-8") as f:
            f.write(raw)
    except Exception as e:
        logger.debug(f"File quali cache write: {e}")


# --- ДЕКОРАТОРЫ --- #

def cache_result(ttl: int = 300, key_prefix: str = "", *, is_complete: Callable[[Any], bool] | None = None):
    def decorator(func):
        flights = SingleFlight()
        async def read_through(cache_key, args, kwargs):
            if _REDIS_CLIENT is not None:
                try:
                    full_key = f"f1bot:cache:{cache_key}"
                    cached_data = await _REDIS_CLIENT.get(full_key)
                    if cached_data:
                        return (await asyncio.to_thread(cache_codec.unpack, cache_key, cached_data))[1]
                except Exception as e:
                    logger.debug(f"Redis READ error: {e}")

            cached = _memory_cache_get(cache_key)
            if cached is None:
                cached = await asyncio.to_thread(_fallback_cache_get, cache_key)
            if cached is not None:
                return cached

            result = await func(*args, **kwargs)

            should_cache = True
            cache_ttl = ttl
            if result is None:
                should_cache = False
            elif isinstance(result, (list, tuple, dict)) and not result:
                should_cache = False
            elif (isinstance(result, pd.DataFrame) and result.empty) or (
                is_complete is not None and not is_complete(result)
            ):
                cache_ttl = min(ttl, 60)

            if should_cache:
                if _REDIS_CLIENT is not None:
                    try:
                        packed = await asyncio.to_thread(cache_codec.pack, cache_key, result, time.time() + cache_ttl)
                        await _REDIS_CLIENT.setex(f"f1bot:cache:{cache_key}", cache_ttl, packed)
                    except Exception as e:
                        logger.debug(f"Redis WRITE error: {e}")
                await asyncio.to_thread(_fallback_cache_set, cache_key, result, cache_ttl)

            return result

        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            cache_key = _cache_key(key_prefix, func.__name__, args, kwargs)
            if _REDIS_CLIENT is None:
                cached = _memory_cache_get(cache_key)
                if cached is not None:
                    return cached
            return await flights.run(cache_key, lambda: read_through(cache_key, args, kwargs))

        return wrapper

    return decorator


# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ --- #

async def _run_sync(func, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, functools.partial(func, *args, **kwargs))


@functools.lru_cache(maxsize=1)
def _profile_ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _profile_http_session() -> aiohttp.ClientSession:
    """Reuse CA configuration, but never share a session across event loops."""
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(ssl=_profile_ssl_context()),
        headers={"User-Agent": "TurboTears/1.0 (independent non-commercial motorsport statistics service) aiohttp"},
    )


# --- ОСНОВНАЯ ЛОГИКА (Синхронная часть) --- #

def get_season_schedule_short(season: int) -> list[dict]:
    if season in calendars.PUBLISHED:
        return calendars.races(calendars.calendar(season))
    try:
        schedule = fastf1.get_event_schedule(season)
        if schedule is None or schedule.empty:
            return []
    except Exception as e:
        logger.error(f"Failed to get schedule for {season}: {e}")
        return []

    races: list[dict] = []

    def event_markers(row_data) -> str:
        return " ".join(str(row_data.get(field) or "") for field in
                        ("EventFormat", "EventName", "OfficialEventName")).lower()

    for _, row in schedule.iterrows():
        try:
            event_name = row.get("EventName")
            if not isinstance(event_name, str) or not event_name: continue

            round_val = row.get("RoundNumber")
            try:
                round_num = int(round_val)
            except:
                continue

            if round_num <= 0: continue

            country = str(row.get("Country") or "")
            location = str(row.get("Location") or "")

            race_dt_utc = None
            quali_dt_utc = None
            sprint_dt_utc = None
            sprint_quali_dt_utc = None
            first_session_dt_utc = None
            practice_start_utc: dict[int, str] = {}
            session_statuses = {}
            status_names = {
                "Race": "race_status", "Qualifying": "qualifying_status", "Sprint": "sprint_status",
                "Sprint Qualifying": "sprint_qualifying_status", "Sprint Shootout": "sprint_qualifying_status",
            }
            for i in range(1, 9):
                name_col = f"Session{i}"
                date_col = f"Session{i}DateUtc"
                if name_col in row and date_col in row:
                    sess_name = str(row[name_col]) if pd.notna(row[name_col]) else ""
                    status_value = row.get(f"Session{i}Status")
                    explicit_status = str(status_value).strip().lower() if pd.notna(status_value) else ""
                    annotated = re.fullmatch(r"(.+?)\s*\((cancelled|canceled|postponed|delayed)\)", sess_name, re.IGNORECASE)
                    if annotated:
                        sess_name, explicit_status = annotated[1], annotated[2].lower()
                    practice_match = re.fullmatch(r"(?:Free )?Practice ([123])", sess_name)
                    status_key = f"practice{practice_match[1]}_status" if practice_match else status_names.get(sess_name)
                    if status_key and explicit_status in {"cancelled", "canceled", "postponed", "delayed"}:
                        session_statuses[status_key] = explicit_status
                    if pd.notna(row[date_col]):
                        session_dt_utc = row[date_col].to_pydatetime()
                        if session_dt_utc.tzinfo is None:
                            session_dt_utc = session_dt_utc.replace(tzinfo=timezone.utc)
                        if first_session_dt_utc is None or session_dt_utc < first_session_dt_utc:
                            first_session_dt_utc = session_dt_utc
                        if sess_name == "Race":
                            race_dt_utc = session_dt_utc
                        if sess_name == "Qualifying":
                            quali_dt_utc = session_dt_utc
                        if sess_name == "Sprint":
                            sprint_dt_utc = session_dt_utc
                        if sess_name in ("Sprint Qualifying", "Sprint Shootout"):
                            sprint_quali_dt_utc = session_dt_utc
                        if practice_match:
                            practice_start_utc[int(practice_match.group(1))] = session_dt_utc.isoformat()

            if race_dt_utc:
                if race_dt_utc.tzinfo is None:
                    race_dt_utc = race_dt_utc.replace(tzinfo=timezone.utc)
                race_start_utc = race_dt_utc.isoformat()
                date_iso = race_dt_utc.date().isoformat()
            else:
                try:
                    event_dt = row.get("EventDate")
                    if pd.notna(event_dt):
                        date_iso = event_dt.to_pydatetime().date().isoformat()
                    else:
                        date_iso = _date.today().isoformat()
                except:
                    date_iso = _date.today().isoformat()
                race_start_utc = None

            quali_start_utc = None
            if quali_dt_utc is not None:
                if quali_dt_utc.tzinfo is None:
                    quali_dt_utc = quali_dt_utc.replace(tzinfo=timezone.utc)
                quali_start_utc = quali_dt_utc.isoformat()

            sprint_start_utc = None
            if sprint_dt_utc is not None:
                if sprint_dt_utc.tzinfo is None:
                    sprint_dt_utc = sprint_dt_utc.replace(tzinfo=timezone.utc)
                sprint_start_utc = sprint_dt_utc.isoformat()

            sprint_quali_start_utc = None
            if sprint_quali_dt_utc is not None:
                if sprint_quali_dt_utc.tzinfo is None:
                    sprint_quali_dt_utc = sprint_quali_dt_utc.replace(tzinfo=timezone.utc)
                sprint_quali_start_utc = sprint_quali_dt_utc.isoformat()

            markers = event_markers(row)
            races.append({
                "round": round_num,
                "event_name": event_name,
                "country": country,
                "location": location,
                "date": date_iso,
                "first_session_start_utc": first_session_dt_utc.isoformat() if first_session_dt_utc else None,
                "race_start_utc": race_start_utc,
                "quali_start_utc": quali_start_utc,
                "sprint_start_utc": sprint_start_utc,
                "sprint_quali_start_utc": sprint_quali_start_utc,
                "practice1_start_utc": practice_start_utc.get(1),
                "practice2_start_utc": practice_start_utc.get(2),
                "practice3_start_utc": practice_start_utc.get(3),
                "available_practice_sessions": sorted(practice_start_utc),
                "is_sprint_weekend": bool(sprint_dt_utc or sprint_quali_dt_utc),
                "is_cancelled": any(marker in markers for marker in ("cancel", "abandon", "postpon", "отмен", "перенес")),
                **session_statuses,
                "is_postponed": any(marker in markers for marker in ("postpon", "перенес")) and not any(
                    marker in markers for marker in ("cancel", "abandon", "отмен")
                ),
            })
        except Exception:
            continue

    return races


def get_driver_standings_df(season: int, round_number: Optional[int] = None) -> pd.DataFrame:
    ergast = Ergast()
    try:
        if round_number is None:
            res = ergast.get_driver_standings(season=season)
        else:
            res = ergast.get_driver_standings(season=season, round=round_number)

        if res.content and len(res.content) > 0:
            df = res.content[0]
            return sort_standings_zero_last(df)
        return pd.DataFrame()
    except Exception as e:
        logger.error(f"Ergast API error (drivers): {e}")
        return pd.DataFrame()


def get_constructor_standings_df(season: int, round_number: Optional[int] = None) -> pd.DataFrame:
    ergast = Ergast()
    try:
        if round_number is None:
            res = ergast.get_constructor_standings(season=season)
        else:
            res = ergast.get_constructor_standings(season=season, round=round_number)

        if res.content and len(res.content) > 0:
            df = res.content[0]
            return sort_standings_zero_last(df)
        return pd.DataFrame()
    except Exception as e:
        logger.error(f"Ergast API error (constructors): {e}")
        return pd.DataFrame()


# Очки за позицию в гонке (стандартная система ФИА)
F1_RACE_POINTS_BY_POSITION = {1: 25, 2: 18, 3: 15, 4: 12, 5: 10, 6: 8, 7: 6, 8: 4, 9: 2, 10: 1}


def points_for_race_position(position: int) -> int:
    """Возвращает очки за этап по позиции (1–10 получают очки)."""
    try:
        pos = int(position)
        return F1_RACE_POINTS_BY_POSITION.get(pos, 0)
    except (TypeError, ValueError):
        return 0


def get_race_results_df(season: int, round_number: int):
    max_retries = 3
    for attempt in range(max_retries):
        try:
            session = fastf1.get_session(season, round_number, "R")
            session.load(telemetry=False, laps=False, weather=False, messages=False)

            if session.results is not None and not session.results.empty:
                return session.results

            if attempt < max_retries - 1:
                logger.warning(
                    f"⚠️ Empty race results for {season} round {round_number} (Attempt {attempt + 1}). Retrying...")
                time.sleep(1.5)
                continue

        # ДОБАВЬТЕ ЭТОТ БЛОК:
        except SessionNotAvailableError:
            # Это нормальная ошибка, если гонки еще не было. Не надо Retry, просто выходим.
            logger.warning(f"Results not available yet for {season} round {round_number}")
            return pd.DataFrame()

        except Exception as e:
            logger.error(f"❌ FastF1 error: {e}")
            if attempt < max_retries - 1:
                time.sleep(1.5)
            else:
                return pd.DataFrame()

    return pd.DataFrame()


def get_sprint_results_df(season: int, round_number: int) -> pd.DataFrame:
    """Результаты спринта (session='S')."""
    max_retries = 2
    for attempt in range(max_retries):
        try:
            session = fastf1.get_session(season, round_number, "S")
            session.load(telemetry=False, laps=False, weather=False, messages=False)
            if session.results is not None and not session.results.empty:
                return session.results
            if attempt < max_retries - 1:
                time.sleep(1)
        except SessionNotAvailableError:
            logger.warning(f"Sprint results not available yet for {season} round {round_number}")
            return pd.DataFrame()
        except Exception as e:
            logger.error(f"Sprint results error {season}/{round_number}: {e}")
            if attempt < max_retries - 1:
                time.sleep(1)
            else:
                return pd.DataFrame()
    return pd.DataFrame()


def get_practice_results(
    season: int,
    round_number: int,
    session_number: int,
    limit: int = 100,
) -> list[dict]:
    """Fastest lap classification for FP1, FP2 or FP3."""
    if session_number not in {1, 2, 3}:
        raise ValueError("Practice session must be 1, 2 or 3")

    try:
        session = fastf1.get_session(season, round_number, f"FP{session_number}")
        session.load(telemetry=False, laps=True, weather=False, messages=False)
    except SessionNotAvailableError:
        return []
    except Exception as exc:
        logger.warning(
            "Practice results unavailable for %s round %s FP%s: %s",
            season,
            round_number,
            session_number,
            exc,
        )
        return []

    try:
        laps = session.laps
    except DataNotLoadedError:
        return []
    if laps is None or laps.empty or "Driver" not in laps.columns or "LapTime" not in laps.columns:
        return []

    driver_details: dict[str, dict[str, str]] = {}
    try:
        session_results = session.results
    except DataNotLoadedError:
        session_results = None
    if session_results is not None and not session_results.empty:
        for _, driver_row in session_results.iterrows():
            code = str(driver_row.get("Abbreviation") or "").strip().upper()
            if not code:
                continue
            first_name = str(driver_row.get("FirstName") or "").strip()
            last_name = str(driver_row.get("LastName") or "").strip()
            driver_details[code] = {
                "name": f"{first_name} {last_name}".strip() or code,
                "team": str(driver_row.get("TeamName") or "").strip(),
            }

    timed_rows: list[dict] = []
    for raw_code, driver_laps in laps.groupby("Driver"):
        code = str(raw_code or "").strip().upper()
        if not code:
            continue
        valid_laps = driver_laps[driver_laps["LapTime"].notna()]
        if valid_laps.empty:
            continue
        fastest_index = valid_laps["LapTime"].idxmin()
        fastest_lap = valid_laps.loc[fastest_index]
        lap_time = fastest_lap.get("LapTime")
        try:
            best_seconds = float(pd.to_timedelta(lap_time).total_seconds())
        except (TypeError, ValueError):
            continue
        details = driver_details.get(code, {})
        timed_rows.append({
            "driver": code,
            "name": details.get("name") or code,
            "team": details.get("team") or str(fastest_lap.get("Team") or "").strip(),
            "best": _format_quali_time(lap_time) or "—",
            "sector1": _format_quali_time(fastest_lap.get("Sector1Time")) or "—",
            "sector2": _format_quali_time(fastest_lap.get("Sector2Time")) or "—",
            "sector3": _format_quali_time(fastest_lap.get("Sector3Time")) or "—",
            "best_seconds": best_seconds,
            "laps": int(len(driver_laps)),
        })

    timed_rows.sort(key=lambda row: row["best_seconds"])
    if not timed_rows:
        return []
    leader_seconds = timed_rows[0]["best_seconds"]
    results: list[dict] = []
    for position, row in enumerate(timed_rows[:limit], start=1):
        best_seconds = row.pop("best_seconds")
        results.append({
            **row,
            "position": position,
            "gap": row["best"] if position == 1 else f"+{best_seconds - leader_seconds:.3f}",
        })
    return results


def get_qualifying_results(season: int, round_number: int, limit: int = 100) -> list[dict]:
    # Механизм Retry для квалификации тоже не помешает
    max_retries = 2
    for attempt in range(max_retries):
        try:
            session = fastf1.get_session(season, round_number, "Q")
            session.load(telemetry=False, laps=False, weather=False, messages=False)

            if session.results is None or session.results.empty:
                if attempt < max_retries - 1:
                    time.sleep(1)
                    continue
                return []

            results = []
            best_seconds_list = []
            for row in session.results.itertuples(index=False):
                pos = getattr(row, "Position", None)
                if pd.isna(pos): continue

                try:
                    pos_int = int(pos)
                except:
                    continue

                code = getattr(row, "Abbreviation", None) or getattr(row, "DriverNumber", "?")
                name = getattr(row, "LastName", "") or code

                # Время (Q1, Q2, Q3)
                q3 = getattr(row, "Q3", None)
                q2 = getattr(row, "Q2", None)
                q1 = getattr(row, "Q1", None)

                best_time = None
                for t in [q3, q2, q1]:
                    if pd.notna(t):
                        best_time = t
                        break

                best_str = _format_quali_time(best_time) if best_time is not None else "-"
                best_sec = pd.to_timedelta(best_time).total_seconds() if best_time is not None and pd.notna(best_time) else None
                if best_sec is not None:
                    best_seconds_list.append(best_sec)

                results.append({
                    "position": pos_int,
                    "driver": code,
                    "name": name,
                    "team": getattr(row, "TeamName", "") if pd.notna(getattr(row, "TeamName", None)) else "",
                    "best": best_str,
                    "best_seconds": best_sec,
                })

            min_sec = min(best_seconds_list) if best_seconds_list else None
            for r in results:
                bs = r.pop("best_seconds", None)
                if bs is None or min_sec is None:
                    r["gap"] = "—"
                elif bs <= min_sec:
                    r["gap"] = r["best"]
                else:
                    r["gap"] = f"+{bs - min_sec:.3f}"

            results.sort(key=lambda r: r["position"])
            return results[:limit]

        except Exception as e:
            logger.error(f"Quali load error {season}/{round_number}: {e}")
            if attempt < max_retries - 1:
                time.sleep(1)
    return []


def get_sprint_quali_results(season: int, round_number: int, limit: int = 100) -> list[dict]:
    """
    Результаты спринт-квалификации/шут-аута.
    FastF1 session: SQ (новый формат) или SS (старый Sprint Shootout).
    """
    for session_code in ("SQ", "SS"):
        try:
            session = fastf1.get_session(season, round_number, session_code)
            session.load(telemetry=False, laps=False, weather=False, messages=False)
            if session.results is None or session.results.empty:
                continue

            results = []
            best_seconds_list = []
            for row in session.results.itertuples(index=False):
                pos = getattr(row, "Position", None)
                if pd.isna(pos):
                    continue
                try:
                    pos_int = int(pos)
                except Exception:
                    continue

                code = getattr(row, "Abbreviation", None) or getattr(row, "DriverNumber", "?")
                name = getattr(row, "LastName", "") or code

                sq3 = getattr(row, "SQ3", None)
                sq2 = getattr(row, "SQ2", None)
                sq1 = getattr(row, "SQ1", None)
                q3 = getattr(row, "Q3", None)
                q2 = getattr(row, "Q2", None)
                q1 = getattr(row, "Q1", None)

                best_time = None
                for t in [sq3, sq2, sq1, q3, q2, q1]:
                    if pd.notna(t):
                        best_time = t
                        break

                best_str = _format_quali_time(best_time) if best_time is not None else "-"
                best_sec = pd.to_timedelta(best_time).total_seconds() if best_time is not None and pd.notna(best_time) else None
                if best_sec is not None:
                    best_seconds_list.append(best_sec)

                results.append({
                    "position": pos_int,
                    "driver": code,
                    "name": name,
                    "team": getattr(row, "TeamName", "") if pd.notna(getattr(row, "TeamName", None)) else "",
                    "best": best_str,
                    "best_seconds": best_sec,
                })

            min_sec = min(best_seconds_list) if best_seconds_list else None
            for r in results:
                bs = r.pop("best_seconds", None)
                if bs is None or min_sec is None:
                    r["gap"] = "—"
                elif bs <= min_sec:
                    r["gap"] = r["best"]
                else:
                    r["gap"] = f"+{bs - min_sec:.3f}"

            results.sort(key=lambda r: r["position"])
            return results[:limit]
        except SessionNotAvailableError:
            continue
        except Exception as e:
            logger.debug(f"Sprint quali load error {season}/{round_number} [{session_code}]: {e}")
            continue

    return []


def get_latest_quali_results(season: int, max_round: int | None = None, limit: int = 100):
    schedule = get_season_schedule_short(season)
    if not schedule:
        return None, []

    now = datetime.now(timezone.utc)
    passed_rounds = []

    for r in schedule:
        try:
            # Квалификация считается прошедшей, если её старт уже был (не только по дате гонки)
            quali_utc = r.get("quali_start_utc")
            if quali_utc:
                quali_dt = datetime.fromisoformat(quali_utc)
                if quali_dt.tzinfo is None:
                    quali_dt = quali_dt.replace(tzinfo=timezone.utc)
                if now > quali_dt:
                    passed_rounds.append(r["round"])
            else:
                r_date = _date.fromisoformat(r["date"])
                if r_date <= now.date():
                    passed_rounds.append(r["round"])
        except Exception:
            continue

    if max_round:
        passed_rounds = [rn for rn in passed_rounds if rn <= max_round]

    passed_rounds.sort(reverse=True)

    for rn in passed_rounds:
        try:
            res = get_qualifying_results(season, rn, limit)
            if res:
                return rn, res
        except Exception:
            continue

    return None, []


def _format_quali_time(value: Any) -> str | None:
    if value is None: return None
    try:
        td = pd.to_timedelta(value)
    except:
        return None

    if pd.isna(td): return None

    total_seconds = td.total_seconds()
    minutes = int(total_seconds // 60)
    seconds = int(total_seconds % 60)
    millis = int((total_seconds * 1000) % 1000)

    return f"{minutes}:{seconds:02d}.{millis:03d}"


def get_event_details(season: int, round_number: int) -> dict | None:
    if season in calendars.PUBLISHED:
        return calendars.details(season, round_number)
    try:
        schedule = fastf1.get_event_schedule(season)
        row = schedule.loc[schedule["RoundNumber"] == round_number]

        if row.empty: return None
        event = row.iloc[0]

        def safe_str(val):
            return str(val) if pd.notna(val) else ""

        details = {
            "round": int(event["RoundNumber"]),
            "event_name": safe_str(event["EventName"]),
            "official_name": safe_str(event["OfficialEventName"]),
            "country": safe_str(event["Country"]),
            "location": safe_str(event["Location"]),
            "event_format": safe_str(event["EventFormat"]),
            "sessions": get_weekend_schedule(season, round_number)
        }
        return details
    except Exception as e:
        logger.error(f"Event details error: {e}")
        return None


def get_weekend_schedule(season: int, round_number: int) -> list[dict]:
    if season in calendars.PUBLISHED:
        return (calendars.details(season, round_number) or {}).get("sessions", [])
    try:
        schedule = fastf1.get_event_schedule(season)
        row = schedule.loc[schedule["RoundNumber"] == round_number]
        if row.empty: return []
        row = row.iloc[0]
        sessions: list[dict] = []

        for i in range(1, 9):
            name_col = f"Session{i}"
            date_col = f"Session{i}DateUtc"

            if name_col not in row.index or date_col not in row.index: continue

            sess_name = row[name_col]
            sess_dt = row[date_col]

            if pd.isna(sess_name) or pd.isna(sess_dt): continue

            dt_utc = sess_dt.to_pydatetime()
            if dt_utc.tzinfo is None: dt_utc = dt_utc.replace(tzinfo=timezone.utc)

            sessions.append({
                "name": str(sess_name),
                "utc_iso": dt_utc.isoformat(),
            })
        return sessions
    except Exception as e:
        logger.error(f"Weekend schedule error: {e}")
        return []


# --- OPENF1: LIVE TIMING (результаты сразу после сессии) --- #
# Используем /position для моментальных результатов без ожидания официальных протоколов FIA.

OPENF1_BASE = "https://api.openf1.org/v1"


async def _openf1_get(path: str, *, status_sink: dict | None = None, **params) -> list | None:
    """GET запрос к OpenF1 API. Возвращает список записей или None при ошибке."""
    url = f"{OPENF1_BASE}/{path}"
    try:
        # На локальных Python-сборках системная цепочка CA часто не видит
        # сертификат OpenF1. Используем общий клиент с certifi, как для
        # остальных внешних источников проекта.
        access_token = (
            os.getenv("OPENF1_ACCESS_TOKEN")
            or os.getenv("OPENF1_API_KEY")
            or ""
        ).strip()
        headers = {"Authorization": f"Bearer {access_token}"} if access_token else None
        async with _profile_http_session() as session:
            async with budgeted_get(
                session, url,
                params=params,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    if status_sink is not None:
                        status_sink["http_status"] = resp.status
                    if resp.status == 401:
                        logger.info(
                            "OpenF1 %s requires authentication while a live session is active",
                            path,
                        )
                    elif resp.status == 429 or resp.status >= 500:
                        logger.warning("OpenF1 %s returned HTTP %s", path, resp.status)
                    return None
                return await resp.json()
    except CoolingDown:
        if status_sink is not None:
            status_sink["http_status"] = 429
        return None
    except Exception as e:
        if status_sink is not None:
            status_sink["error"] = type(e).__name__
        logger.warning("OpenF1 %s request failed: %s", path, e)
        return None


async def _openf1_get_latest_session() -> dict | None:
    """Текущая/последняя сессия (session_key=latest)."""
    data = await _openf1_get("sessions", session_key="latest")
    if not data or not isinstance(data, list):
        return None
    return data[0] if data else None


def _openf1_position_final_from_rows(rows: list) -> list[dict]:
    """Из сырых записей position берём последнюю позицию по времени для каждого пилота."""
    from collections import defaultdict
    by_driver: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for row in rows:
        dn = row.get("driver_number")
        pos = row.get("position")
        dt = row.get("date")
        if dn is not None and pos is not None and dt:
            by_driver[dn].append((dt, pos))
    result = []
    for driver_number, pairs in by_driver.items():
        pairs.sort(key=lambda x: x[0], reverse=True)
        result.append({"driver_number": driver_number, "position": pairs[0][1]})
    result.sort(key=lambda x: x["position"])
    return result


async def _openf1_get_position_final(session_key: int) -> list[dict]:
    """Финальные позиции в сессии (последнее известное положение по времени)."""
    rows = await _openf1_get("position", session_key=session_key)
    if not rows:
        return []
    return _openf1_position_final_from_rows(rows)


# Минимальный статический маппинг только как последний резерв (OpenF1 и standings могут быть пусты)
_DRIVER_NUMBER_TO_CODE_FALLBACK: dict[int, str] = {
    1: "VER", 44: "HAM", 4: "NOR", 81: "PIA", 16: "LEC", 55: "SAI",
}


@cache_result(ttl=600, key_prefix="openf1_sessions_v1")
async def _openf1_season_sessions(season: int):
    return await _openf1_get("sessions", year=season)


def _missing_driver_info(drivers, numbers):
    return any(
        not valid_classification_identity(drivers.get(number, {}).get("code"), drivers.get(number, {}).get("name"))
        for number in numbers
    )


async def _openf1_get_drivers_for_session(
    session_key: int,
    meeting_key: int | None = None,
    required: set[int] | None = None,
) -> dict[int, dict]:
    """driver_number -> {code, name} с несколькими резервными запросами OpenF1."""
    out: dict[int, dict] = {}

    def _add(d: dict) -> None:
        num = d.get("driver_number")
        if num is None:
            return
        try:
            num = int(num)
        except (TypeError, ValueError):
            return
        code = (d.get("name_acronym") or "").strip() or (d.get("last_name") or "")[:3].upper()
        name = (d.get("full_name") or d.get("last_name") or "").strip()
        incoming = {"code": code, "name": name or code}
        if d.get("team_name"):
            incoming["team"] = d["team_name"]
        current = out.get(num)
        if current is None:
            out[num] = incoming
            return
        # Более широкий резервный запрос должен уметь заполнить поля, которые
        # session-scoped endpoint временно вернул как пустые/"?".
        if not current.get("code") or current.get("code") == "?":
            current["code"] = incoming["code"]
        current_name = str(current.get("name") or "").strip()
        current_code = str(current.get("code") or "").strip()
        if (
            not current_name
            or current_name == "?"
            or current_name == current_code
            or (len(current_name) <= 4 and current_name.isalpha() and current_name.isupper())
        ):
            current["name"] = incoming["name"]

    data = await _openf1_get("drivers", session_key=session_key)
    if data:
        for d in data:
            _add(d)

    if meeting_key is not None and (not out or _missing_driver_info(out, required or out)):
        meeting_data = await _openf1_get("drivers", meeting_key=meeting_key)
        if meeting_data:
            for d in meeting_data:
                _add(d)

    # A season-independent roster can map a reused number to the wrong driver.
    return out


def _openf1_match_round_from_schedule(schedule, session, season, name):
    """Sprint sessions share session_type with the GP. Match the exact session instead."""
    from app.services.race_schedule import parse_utc_iso

    if not session or session.get("is_cancelled") or session.get("session_key") is None:
        return None
    if session.get("year") != season or session.get("session_name") != name:
        return None
    start = parse_utc_iso(session.get("date_start"))
    if start is None:
        return None
    field = "race_start_utc" if name == "Race" else "quali_start_utc"
    for race in schedule or []:
        if race.get("is_cancelled") or race.get("is_testing"):
            continue
        if race.get("meeting_key") is not None and race["meeting_key"] != session.get("meeting_key"):
            continue
        planned = parse_utc_iso(race.get(field))
        if planned and abs(start - planned) <= timedelta(hours=12):
            return race.get("round")
    return None


def _format_quali_time_ms(ms: float | None) -> str:
    """Форматирует время круга из миллисекунд в M:SS.mmm."""
    if ms is None or ms <= 0:
        return "—"
    try:
        sec = ms / 1000.0
        m = int(sec // 60)
        s = sec % 60
        return f"{m}:{s:06.3f}" if m > 0 else f"{s:.3f}"
    except Exception:
        return "—"


def _lap_duration_to_ms(row: dict) -> float | None:
    """Из записи /laps извлекает длительность круга в миллисекундах. OpenF1 отдаёт lap_duration в секундах."""
    raw_ms = row.get("lap_duration_ms") or row.get("duration_ms")
    if raw_ms is not None:
        try:
            return float(raw_ms)
        except (TypeError, ValueError):
            pass
    sec = row.get("lap_duration")
    if sec is not None:
        try:
            return float(sec) * 1000.0
        except (TypeError, ValueError):
            pass
    return None


async def _openf1_get_best_lap_per_driver(session_key: int) -> dict[int, float]:
    """Для сессии возвращает driver_number -> лучший lap_duration в мс (минимум)."""
    laps = await _openf1_get("laps", session_key=session_key)
    if not laps:
        return {}
    best: dict[int, float] = {}
    for row in laps:
        if row.get("is_pit_out_lap") is True:
            continue
        dn = row.get("driver_number")
        if dn is None:
            continue
        duration_ms = _lap_duration_to_ms(row)
        if duration_ms is not None and duration_ms > 0:
            if dn not in best or duration_ms < best[dn]:
                best[dn] = duration_ms
    return best


def _openf1_practice_session_matches(
    session: dict,
    event: dict,
    session_number: int,
) -> bool:
    """Match an OpenF1 practice session to one calendar round without guessing another event."""
    session_name = str(session.get("session_name") or "").strip().lower()
    session_type = str(session.get("session_type") or "").strip().lower()
    expected_names = {
        f"practice {session_number}",
        f"free practice {session_number}",
        f"fp{session_number}",
    }
    if session_type != "practice" or session_name not in expected_names:
        return False

    raw_start = str(event.get(f"practice{session_number}_start_utc") or "")
    if raw_start and str(session.get("date_start") or "")[:10] == raw_start[:10]:
        return True

    event_location = str(event.get("location") or "").strip().lower()
    session_location = " ".join(
        str(session.get(key) or "").strip().lower()
        for key in ("location", "circuit_short_name")
    )
    if not event_location or not session_location:
        return False
    if event_location not in session_location and session_location not in event_location:
        return False

    # Some schedule providers omit individual practice timestamps. In that case,
    # a location match plus a date within the same race weekend is sufficiently strict.
    try:
        race_date = datetime.fromisoformat(str(event.get("date") or "")[:10]).date()
        session_date = datetime.fromisoformat(str(session.get("date_start") or "")[:10]).date()
    except ValueError:
        return False
    return 0 <= (race_date - session_date).days <= 4


def _format_openf1_sector(raw_seconds: Any) -> str:
    try:
        seconds = float(raw_seconds)
    except (TypeError, ValueError):
        return "—"
    if seconds <= 0:
        return "—"
    minutes = int(seconds // 60)
    return f"{minutes}:{seconds % 60:06.3f}"


async def openf1_get_practice_for_round(
    season: int,
    round_num: int,
    session_number: int,
    limit: int = 100,
) -> list[dict]:
    """Return an FP classification from OpenF1, including gaps, sectors and lap counts."""
    if session_number not in {1, 2, 3}:
        raise ValueError("Practice session must be 1, 2 or 3")

    schedule = await get_season_schedule_short_async(season)
    event = next((row for row in (schedule or []) if row.get("round") == round_num), None)
    if not event:
        return []

    sessions = await _openf1_season_sessions(season)
    practice_session = next(
        (
            row
            for row in (sessions or [])
            if _openf1_practice_session_matches(row, event, session_number)
        ),
        None,
    )
    if not practice_session or practice_session.get("session_key") is None:
        return []

    session_key = int(practice_session["session_key"])
    laps = await _openf1_get("laps", session_key=session_key)
    if not laps:
        return []
    raw_drivers = await _openf1_get("drivers", session_key=session_key)
    drivers: dict[int, dict] = {}
    for driver in raw_drivers or []:
        try:
            number = int(driver.get("driver_number"))
        except (TypeError, ValueError):
            continue
        drivers[number] = driver

    lap_counts: dict[int, int] = {}
    fastest_by_driver: dict[int, tuple[float, dict]] = {}
    for lap in laps:
        try:
            driver_number = int(lap.get("driver_number"))
        except (TypeError, ValueError):
            continue
        lap_counts[driver_number] = lap_counts.get(driver_number, 0) + 1
        if lap.get("is_pit_out_lap") is True:
            continue
        duration_ms = _lap_duration_to_ms(lap)
        if duration_ms is None or duration_ms <= 0:
            continue
        current = fastest_by_driver.get(driver_number)
        if current is None or duration_ms < current[0]:
            fastest_by_driver[driver_number] = (duration_ms, lap)

    if not fastest_by_driver:
        return []

    ordered = sorted(fastest_by_driver.items(), key=lambda item: item[1][0])[:limit]
    leader_ms = ordered[0][1][0]
    results: list[dict] = []
    for position, (driver_number, (best_ms, lap)) in enumerate(ordered, start=1):
        driver = drivers.get(driver_number, {})
        code = str(driver.get("name_acronym") or "").strip().upper()
        name = str(
            driver.get("full_name")
            or driver.get("broadcast_name")
            or code
            or driver_number
        ).strip()
        gap = _format_quali_time_ms(best_ms) if position == 1 else f"+{(best_ms - leader_ms) / 1000:.3f}"
        results.append({
            "position": position,
            "driver": code or str(driver_number),
            "name": name,
            "team": str(driver.get("team_name") or "").strip(),
            "best": _format_quali_time_ms(best_ms),
            "gap": gap,
            "laps": lap_counts.get(driver_number, 0),
            "sector1": _format_openf1_sector(lap.get("duration_sector_1")),
            "sector2": _format_openf1_sector(lap.get("duration_sector_2")),
            "sector3": _format_openf1_sector(lap.get("duration_sector_3")),
        })
    return results


async def _formula1_get_text(url: str) -> str | None:
    """Load one public Formula 1 results page without exposing it to the browser."""
    try:
        async with _profile_http_session() as session:
            async with session.get(
                url,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as response:
                if response.status != 200:
                    return None
                return await response.text()
    except Exception as exc:
        logger.debug("Formula1 results page error: %s", exc)
        return None


def _parse_formula1_practice_table(page_html: str, limit: int = 100) -> list[dict]:
    """Convert the official practice classification table to the shared API shape."""
    if not page_html:
        return []
    try:
        document = lxml_html.fromstring(page_html)
    except (TypeError, ValueError):
        return []

    for table in document.xpath("//table"):
        headers = [" ".join(cell.text_content().split()) for cell in table.xpath(".//th")]
        if not {"Pos.", "Driver", "Team", "Time / Gap"}.issubset(headers):
            continue
        results: list[dict] = []
        for table_row in table.xpath(".//tbody/tr"):
            cells = [" ".join(cell.text_content().split()) for cell in table_row.xpath("./td")]
            if len(cells) < 5 or not cells[0].isdigit():
                continue
            position = int(cells[0])
            driver_label = cells[2]
            code_match = re.search(r"([A-Z]{3})$", driver_label)
            driver_code = code_match.group(1) if code_match else ""
            driver_name = (
                driver_label[: code_match.start()].strip()
                if code_match
                else driver_label.strip()
            )
            timing = cells[4] or "—"
            laps_raw = cells[5] if len(cells) > 5 else "0"
            try:
                laps = int(laps_raw)
            except (TypeError, ValueError):
                laps = 0
            results.append({
                "position": position,
                "driver": driver_code or driver_name[:3].upper(),
                "name": driver_name or driver_code,
                "team": cells[3],
                "best": timing if position == 1 else "—",
                "gap": "—" if position == 1 else timing,
                "laps": laps,
                "sector1": "—",
                "sector2": "—",
                "sector3": "—",
            })
        if results:
            return results[:limit]
    return []


async def formula1_get_practice_for_round(
    season: int,
    round_number: int,
    session_number: int,
    limit: int = 100,
) -> list[dict]:
    """Fallback to the official results table when timing APIs are unavailable."""
    if session_number not in {1, 2, 3} or round_number < 1:
        return []
    index_url = f"https://www.formula1.com/en/results/{season}/races"
    index_html = await _formula1_get_text(index_url)
    if not index_html:
        return []

    event_links: list[tuple[str, str]] = []
    pattern = re.compile(
        rf"/en/results/{season}/races/(\d+)/([a-z0-9-]+)/race-result"
    )
    for match in pattern.finditer(index_html):
        event_link = (match.group(1), match.group(2))
        if event_link not in event_links:
            event_links.append(event_link)
    if round_number > len(event_links):
        return []

    race_id, slug = event_links[round_number - 1]
    results_url = (
        f"https://www.formula1.com/en/results/{season}/races/"
        f"{race_id}/{slug}/practice/{session_number}"
    )
    results_html = await _formula1_get_text(results_url)
    return _parse_formula1_practice_table(results_html or "", limit)


def _parse_formula1_race_table(page_html: str) -> pd.DataFrame:
    """Keep the official points and retirement labels, including unclassified cars."""
    if not page_html:
        return pd.DataFrame()
    try:
        document = lxml_html.fromstring(page_html)
    except (TypeError, ValueError):
        return pd.DataFrame()
    for table in document.xpath("//table"):
        headers = [" ".join(cell.text_content().split()) for cell in table.xpath(".//th")]
        if not {"Pos.", "Driver", "Team", "Laps", "Time / Retired", "Pts."}.issubset(headers):
            continue
        results = []
        for row in table.xpath(".//tbody/tr"):
            cells = [" ".join(cell.text_content().split()) for cell in row.xpath("./td")]
            if len(cells) != len(headers):
                return pd.DataFrame()
            values = dict(zip(headers, cells))
            label = values["Driver"]
            code = re.search(r"([A-Z]{3})$", label)
            try:
                points = float(values["Pts."])
                laps = int(values["Laps"])
            except (ValueError, TypeError):
                return pd.DataFrame()
            if not code or not pd.notna(points) or points < 0 or points == float('inf'):
                return pd.DataFrame()
            name = label[:code.start()].strip()
            first, _, last = name.partition(' ')
            position_label = values["Pos."]
            if not position_label.isdigit() and position_label not in {"NC", "DQ", "DSQ"}:
                return pd.DataFrame()
            position = int(position_label) if position_label.isdigit() else len(results) + 1
            timing = values["Time / Retired"]
            status = "Disqualified" if position_label in {"DQ", "DSQ"} else "DNF" if timing in {"DNF", "DNS", "DSQ"} else "Finished" if position == 1 or timing.startswith('+') else timing
            results.append({"Position": position, "Abbreviation": code.group(1),
                            "FirstName": first, "LastName": last, "TeamName": values["Team"],
                            "DriverNumber": values.get("No.", ""), "Laps": laps,
                            "Points": points, "Time": timing if status == "Finished" else None,
                            "Status": status, "DataComplete": True})
        # An empty or partially published table must never become a classification.
        if len(results) < 10 or results[0]["Position"] != 1 or results[0]["Points"] <= 0:
            return pd.DataFrame()
        codes = [row["Abbreviation"] for row in results]
        positions = [row["Position"] for row in results]
        if len(codes) != len(set(codes)) or positions != list(range(1, len(results) + 1)):
            return pd.DataFrame()
        return pd.DataFrame(results)
    return pd.DataFrame()


@cache_result(ttl=300, key_prefix="formula1_race_v1")
async def formula1_get_race_for_round(season: int, round_number: int) -> pd.DataFrame:
    """Resolve the requested round from the official season index, never from latest."""
    if season < 1950 or not 1 <= round_number <= 100:
        return pd.DataFrame()
    snapshot_path = _cache_dir / 'published_race_results' / f'{season}-{round_number}.json'
    def saved_result():
        try:
            import json
            snapshot = json.loads(snapshot_path.read_text(encoding='utf-8'))
            if not isinstance(snapshot, dict):
                return pd.DataFrame()
            source_pattern = rf'https://www\.formula1\.com/en/results/{season}/races/\d+/[a-z0-9-]+/race-result'
            if snapshot.get('season') != season or snapshot.get('round') != round_number or not re.fullmatch(source_pattern, snapshot.get('source_url', '')):
                return pd.DataFrame()
            return _parse_formula1_race_table(snapshot.get('table_html', ''))
        except (OSError, ValueError, TypeError):
            return pd.DataFrame()
    index = await _formula1_get_text(f"https://www.formula1.com/en/results/{season}/races")
    links = list(dict.fromkeys(re.findall(
        rf"/en/results/{season}/races/(\d+)/([a-z0-9-]+)/race-result", index or "")))
    if round_number > len(links):
        return await asyncio.to_thread(saved_result)
    race_id, slug = links[round_number - 1]
    source_url = f"https://www.formula1.com/en/results/{season}/races/{race_id}/{slug}/race-result"
    html = await _formula1_get_text(source_url)
    result = _parse_formula1_race_table(html or "")
    if result.empty:
        return await asyncio.to_thread(saved_result)
    # Retain the published table across provider outages and container rebuilds.
    def preserve():
        import json
        document = lxml_html.fromstring(html)
        table = next(table for table in document.xpath('//table') if not _parse_formula1_race_table(lxml_html.tostring(table, encoding='unicode')).empty)
        snapshot = {'season': season, 'round': round_number, 'source_url': source_url,
                    'checked_at': datetime.now(timezone.utc).isoformat(),
                    'table_html': lxml_html.tostring(table, encoding='unicode')}
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=snapshot_path.parent, delete=False) as output:
                temporary = pathlib.Path(output.name)
                json.dump(snapshot, output, ensure_ascii=False)
            temporary.replace(snapshot_path)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()
    try:
        await asyncio.to_thread(preserve)
    except (OSError, ValueError, StopIteration) as exc:
        logger.debug('Could not retain published race classification: %s', exc)
    return result


async def openf1_get_quali_results_live(season: int, limit: int = 100) -> tuple[int | None, list[dict]]:
    """
    Результаты квалификации из OpenF1 (моментально после сессии).
    Возвращает (round_num, list[{position, driver, name, best}]).
    best берётся из /laps (минимальный lap_duration_ms по пилоту).
    """
    session = await _openf1_get_latest_session()
    schedule = await get_season_schedule_short_async(season)
    round_num = _openf1_match_round_from_schedule(schedule, session, season, "Qualifying")
    if round_num is None:
        return None, []
    session_key = session["session_key"]
    positions = await _openf1_get_position_final(session_key)
    drivers_map = await _openf1_get_drivers_for_session(session_key, session.get("meeting_key"))
    best_laps = await _openf1_get_best_lap_per_driver(session_key)
    valid_ms = [best_laps.get(p.get("driver_number")) for p in positions if best_laps.get(p.get("driver_number"))]
    min_ms = min(valid_ms) if valid_ms else None
    results = []
    standings_map = await _get_driver_number_to_info_from_standings(season, round_num)
    for p in positions[:limit]:
        dn = p.get("driver_number")
        info = drivers_map.get(dn, {})
        standings_info = standings_map.get(dn, {}) if dn is not None else {}
        code = str(info.get("code") or "").strip()
        if not code or code == "?":
            code = str(standings_info.get("code") or "").strip()
        name = str(info.get("name") or "").strip()
        if not name or name == "?" or name == code:
            name = str(standings_info.get("name") or "").strip()
        best_ms = best_laps.get(dn) if dn is not None else None
        best_str = _format_quali_time_ms(best_ms) if best_ms else "—"
        if best_ms is None or min_ms is None:
            gap_str = "—"
        elif best_ms <= min_ms:
            gap_str = best_str
        else:
            gap_str = f"+{(best_ms - min_ms) / 1000:.3f}"
        results.append({
            "position": int(p.get("position", 0)),
            "driver": code or "?",
            "name": name or code or "?",
            "best": best_str,
            "gap": gap_str,
        })
    return round_num, results


async def openf1_get_quali_for_round(season: int, round_num: int, limit: int = 100) -> tuple[int | None, list[dict]]:
    return await _openf1_get_qualifying_classification(
        season, round_num, limit, "quali_start_utc", {"qualifying"},
    )


async def openf1_get_sprint_quali_for_round(season: int, round_num: int, limit: int = 100) -> tuple[int | None, list[dict]]:
    return await _openf1_get_qualifying_classification(
        season, round_num, limit, "sprint_quali_start_utc", {"sprint qualifying", "sprint shootout"},
    )


async def _openf1_get_qualifying_classification(season, round_num, limit, start_key, names):
    from app.services.race_schedule import parse_utc_iso

    schedule = await get_season_schedule_short_async(season)
    event = next((row for row in (schedule or []) if row.get("round") == round_num), None)
    start = parse_utc_iso(event.get(start_key)) if event and not event.get("is_cancelled") else None
    if start is None:
        return None, []

    sessions = await _openf1_season_sessions(season)
    candidates = []
    for session in sessions or []:
        name = str(session.get("session_name") or session.get("session_type") or "").strip().lower()
        if name not in names or session.get("is_cancelled") or session.get("session_key") is None:
            continue
        session_start = parse_utc_iso(session.get("date_start"))
        if session_start is not None and abs(session_start - start) <= timedelta(hours=12):
            candidates.append((abs(session_start - start), session))
    if not candidates:
        return None, []

    _, session = min(candidates, key=lambda item: item[0])
    session_key = session["session_key"]
    classification = await _openf1_get("session_result", session_key=session_key)
    if not classification:
        return None, []

    classified = sorted(
        (row for row in classification
         if type(row.get("position")) is int and row["position"] > 0 and row.get("driver_number") is not None),
        key=lambda row: row["position"],
    )
    if not classified:
        return None, []
    numbers = {int(row["driver_number"]) for row in classified[:limit]}
    drivers = await _openf1_get_drivers_for_session(session_key, session.get("meeting_key"), numbers)
    standings = await _get_driver_number_to_info_from_standings(season, round_num) if _missing_driver_info(drivers, numbers) else {}
    results = []
    for row in classified[:limit]:
        number = int(row["driver_number"])
        info = drivers.get(number, {})
        fallback = standings.get(number, {})
        code = str(info.get("code") or "").strip()
        if not code or code == "?":
            code = str(fallback.get("code") or "").strip()
        name = str(info.get("name") or "").strip()
        if name in {"", "?", code}:
            name = str(fallback.get("name") or "").strip()
        duration = _qualifying_segment_value(row.get("duration"))
        gap = _qualifying_segment_value(row.get("gap_to_leader"))
        best = _format_quali_time_ms(duration * 1000) if duration is not None and duration > 0 else "—"
        results.append({
            "position": row["position"],
            "driver": code or "?",
            "name": name or code or "?",
            **({"team": info["team"]} if info.get("team") else {}),
            "best": best,
            "gap": f"+{gap:.3f}" if gap is not None and gap > 0 else best,
        })
    return round_num, results


def _qualifying_segment_value(value):
    if isinstance(value, list):
        value = next((segment for segment in reversed(value) if segment is not None), None)
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _complete_qualifying_results(rows, limit=100):
    try:
        positions = sorted(int(row.get("position", 0)) for row in rows)
        return (
            len(rows) >= min(10, limit)
            and positions == list(range(1, len(rows) + 1))
            and len({str(row.get("driver")).strip().upper() for row in rows}) == len(rows)
            and all(valid_classification_identity(row.get("driver"), row.get("name")) for row in rows)
        )
    except (TypeError, ValueError):
        return False


def valid_classification_identity(code, name):
    code = str(code or "").strip().upper()
    name = str(name or "").strip()
    return 2 <= len(code) <= 4 and code.isalpha() and "?" not in name and name not in {"", code}


async def get_quali_for_round_async(season: int, round_num: int, limit: int = 100) -> tuple[int | None, list[dict]]:
    """Use one full classification across previews, comparisons and predictions."""
    matched_round, results = await _qualifying_classification(season, round_num)
    return matched_round, results[:limit]


@cache_result(ttl=3600, key_prefix="qualifying_classification_v1",
              is_complete=lambda payload: _complete_qualifying_results(payload[1]))
async def _qualifying_classification(season: int, round_num: int):
    """Prefer the published OpenF1 classification, with FastF1 as a fallback."""
    limit = 100
    try:
        matched_round, results = await openf1_get_quali_for_round(season, round_num, limit=limit)
        if matched_round == round_num and _complete_qualifying_results(results, limit):
            return matched_round, results
    except Exception:
        logger.exception("OpenF1 qualifying unavailable for %s/%s; trying FastF1", season, round_num)
    return round_num, await _get_quali_async(season, round_num, limit)


async def _get_driver_number_to_info_from_standings(season: int, round_num: int | None) -> dict[int, dict]:
    """driver_number (int) -> {code, name}. Источник: standings (Jolpica/Ergast)."""
    df = await get_driver_standings_async(season, round_num)
    out: dict[int, dict] = {}
    if df.empty or "permanentNumber" not in df.columns:
        return out
    for _, row in df.iterrows():
        pn = getattr(row, "permanentNumber", "") or ""
        try:
            num = int(pn)
        except (ValueError, TypeError):
            continue
        code = (getattr(row, "driverCode", "") or "").strip() or "?"
        given = (getattr(row, "givenName", "") or "").strip()
        family = (getattr(row, "familyName", "") or "").strip()
        name = f"{given} {family}".strip() or code
        out[num] = {"code": code, "name": name}
    return out


async def openf1_get_race_results_live(season: int, round_num: int | None = None) -> pd.DataFrame | None:
    """Only serve the GP corresponding to the requested season and round."""
    schedule = await get_season_schedule_short_async(season)
    if round_num is None:
        sessions = [await _openf1_get_latest_session()]
    else:
        schedule = [race for race in schedule or [] if race.get("round") == round_num]
        if not schedule:
            return None
        sessions = await _openf1_get("sessions", year=season, session_name="Race")
    for session in sessions or []:
        effective_round = _openf1_match_round_from_schedule(schedule, session, season, "Race")
        if effective_round is not None:
            session_key = session["session_key"]
            break
    else:
        return None

    positions = await _openf1_get_position_final(session_key)
    drivers_map = await _openf1_get_drivers_for_session(session_key)
    standings_map = await _get_driver_number_to_info_from_standings(season, effective_round)

    rows = []
    for p in positions:
        dn = p.get("driver_number")
        info = drivers_map.get(dn, {})
        st = standings_map.get(dn, {}) if dn is not None else {}
        code = (info.get("code") or st.get("code") or "").strip()
        code = code or (_DRIVER_NUMBER_TO_CODE_FALLBACK.get(dn, "?") if dn is not None else "?")
        name = (info.get("name") or st.get("name") or "").strip() or code
        # Если name — это только код (2–4 заглавные буквы без пробела), не дублируем в FirstName+LastName
        is_code_only = len(name) <= 4 and name.isalpha() and name.isupper() and " " not in name
        if is_code_only:
            first, last = "", name
        else:
            parts = str(name).split(" ", 1)
            first = parts[0] if len(parts) > 0 else ""
            last = parts[1] if len(parts) > 1 else name
        rows.append({
            "Position": int(p.get("position", 0)),
            "Abbreviation": code,
            "FirstName": first,
            "LastName": last,
            "Points": 0,
        })
    return pd.DataFrame(rows) if rows else None


# --- АСИНХРОННЫЕ ОБЕРТКИ (С КЭШИРОВАНИЕМ) --- #
# Бот и Mini App API вызывают одни и те же async-функции ниже:
# запросы и с бота, и с front идут через кэш (Redis или файловый), кэш общий.

async def get_season_schedule_short_async(season: int):
    # The worker atomically replaces shared calendars. Never hide revisions behind Redis.
    if season in calendars.PUBLISHED:
        return await _run_sync(get_season_schedule_short, season)
    return await _fastf1_schedule(season)


@cache_result(ttl=7200, key_prefix="schedule_v4")
async def _fastf1_schedule(season: int):
    return await _run_sync(get_season_schedule_short, season)


def _published_standings(frame: pd.DataFrame, raw_round) -> pd.DataFrame:
    if str(raw_round).isdigit():
        number = int(raw_round)
        if number == 0 and frame["points"].eq(0).all():
            frame.attrs["preseason"] = True
            frame["position"] = 0
            return frame
        frame.attrs["round"] = number
    return sort_standings_zero_last(frame)


@cache_result(ttl=3600, key_prefix="dr_standings_v6", is_complete=lambda frame: not frame.attrs.get("preseason"))
async def get_driver_standings_async(season: int, round_number: int | None = None) -> pd.DataFrame:
    """Асинхронно получает личный зачет (Jolpica API). До первой гонки доступен состав запрошенного сезона."""
    url = f"https://api.jolpi.ca/ergast/f1/{season}/{round_number}/driverStandings.json?limit=100" if round_number else f"https://api.jolpi.ca/ergast/f1/{season}/driverStandings.json?limit=100"

    async with _profile_http_session() as session_req:
        try:
            async with budgeted_get(session_req, url) as response:
                if response.status == 200:
                    data = await response.json()
                    standings_lists = data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])

                    if standings_lists and str(standings_lists[0].get("season", season)) == str(season):
                        driver_standings = standings_lists[0].get("DriverStandings", [])
                        parsed_data = []
                        for ds in driver_standings:
                            driver = ds.get("Driver", {})
                            constructors = ds.get("Constructors", [])
                            constructor = constructors[0] if constructors else {}
                            # positionText "-" означает пилота без места; position может отсутствовать
                            pos_raw = ds.get("position") or ds.get("positionText", "0")
                            try:
                                pos = int(pos_raw) if str(pos_raw).isdigit() else 0
                            except (ValueError, TypeError):
                                pos = 0
                            parsed_data.append(
                                {
                                    "position": pos,
                                    "points": float(ds.get("points", 0.0)),
                                    "wins": int(ds.get("wins", 0)),
                                    "driverCode": driver.get("code", "") or (driver.get("familyName", "")[:3].upper() if driver.get("familyName") else ""),
                                    "givenName": driver.get("givenName", ""),
                                    "familyName": driver.get("familyName", ""),
                                    "driverId": driver.get("driverId", ""),
                                    "permanentNumber": str(driver.get("permanentNumber", "")) if driver.get("permanentNumber") else "",
                                    "constructorId": constructor.get("constructorId", ""),
                                    "constructorName": constructor.get("name", ""),
                                }
                            )

                        df = pd.DataFrame(parsed_data)
                        # Если Jolpica вернул слишком мало пилотов — берём из Ergast
                        if len(df) >= 5:
                            return _published_standings(df, standings_lists[0].get("round"))
                        logger.warning(f"Jolpica returned only {len(df)} drivers for {season}, falling back to Ergast")
        except Exception as e:
            logger.error(f"Jolpica API error (drivers): {e}")

    # Фоллбэк: Ergast для прошедших сезонов
    if season < datetime.now().year:
        try:
            df = await _run_sync(get_driver_standings_df, season, round_number)
            if not df.empty:
                return df
        except Exception as e:
            logger.warning(f"Ergast fallback failed for {season}: {e}")

    # Составы только запрошенного сезона до первой гонки
    if (season == datetime.now().year or season in calendars.PUBLISHED) and round_number is None and await _is_preseason(season):
        df = await _get_drivers_list_ergast(season)
        if not df.empty:
            df.attrs["preseason"] = True
            return df

    return pd.DataFrame()


@cache_result(ttl=3600, key_prefix="con_standings_v6", is_complete=lambda frame: not frame.attrs.get("preseason"))
async def get_constructor_standings_async(season: int, round_number: int | None = None) -> pd.DataFrame:
    """Асинхронно получает кубок конструкторов (Jolpica API). До первой гонки доступен состав запрошенного сезона."""
    url = f"https://api.jolpi.ca/ergast/f1/{season}/{round_number}/constructorStandings.json?limit=100" if round_number else f"https://api.jolpi.ca/ergast/f1/{season}/constructorStandings.json?limit=100"

    async with _profile_http_session() as session_req:
        try:
            async with budgeted_get(session_req, url) as response:
                if response.status == 200:
                    data = await response.json()
                    standings_lists = data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])

                    if standings_lists and str(standings_lists[0].get("season", season)) == str(season):
                        constructor_standings = standings_lists[0].get("ConstructorStandings", [])
                        parsed_data = []
                        for cs in constructor_standings:
                            team = cs.get("Constructor", {})
                            parsed_data.append({
                                "position": int(cs.get("position") or 0),
                                "points": float(cs.get("points", 0.0)),
                                "wins": int(cs.get("wins", 0)),
                                "constructorId": team.get("constructorId", ""),
                                "constructorName": team.get("name", "")
                            })
                        df = pd.DataFrame(parsed_data)
                        if len(df) >= 3:
                            return _published_standings(df, standings_lists[0].get("round"))
                        logger.warning(f"Jolpica returned only {len(df)} constructors for {season}, falling back to Ergast")
        except Exception as e:
            logger.error(f"Jolpica API error (constructors): {e}")

    if season < datetime.now().year:
        try:
            df = await _run_sync(get_constructor_standings_df, season, round_number)
            if not df.empty:
                return df
        except Exception as e:
            logger.warning(f"Ergast fallback failed for constructors {season}: {e}")

    # Команды только запрошенного сезона
    if (season == datetime.now().year or season in calendars.PUBLISHED) and round_number is None and await _is_preseason(season):
        df = await _get_constructors_list_ergast(season)
        if not df.empty:
            df.attrs["preseason"] = True
            return df

    return pd.DataFrame()


# ==========================================
# СКРЫТЫЕ ФУНКЦИИ ГЕНЕРАЦИИ МЕЖСЕЗОНЬЯ
# ==========================================

async def _is_preseason(season: int) -> bool:
    """Only an actual calendar can justify a zero-point preseason roster."""
    try:
        schedule = await get_season_schedule_short_async(season)
        starts = [datetime.fromisoformat(r["race_start_utc"]) for r in schedule if r.get("race_start_utc") and not r.get("is_cancelled")]
        starts = [start.replace(tzinfo=timezone.utc) if start.tzinfo is None else start for start in starts]
        return bool(starts) and datetime.now(timezone.utc) < min(starts)
    except Exception:
        return False

async def _get_drivers_list_ergast(season: int) -> pd.DataFrame:
    """Список пилотов сезона из Ergast (без очков). Для избранного/составов до первой гонки."""
    async with _profile_http_session() as session:
        for base in _ERGAST_BASES:
            try:
                data = await _fetch_json(session, f"{base}/{season}/drivers.json?limit=50")
                if not data:
                    continue
                table = data.get("MRData", {}).get("DriverTable", {})
                drivers = table.get("Drivers", [])
                if not drivers or str(table.get("season", season)) != str(season):
                    continue
                parsed = []
                for d in drivers:
                    code = (d.get("code") or "").strip() or (d.get("familyName", "")[:3].upper() if d.get("familyName") else "?")
                    parsed.append({
                        "position": 0,
                        "points": 0.0,
                        "driverCode": code,
                        "givenName": d.get("givenName", ""),
                        "familyName": d.get("familyName", ""),
                        "driverId": d.get("driverId", ""),
                        "permanentNumber": str(d.get("permanentNumber", "")) if d.get("permanentNumber") else "",
                        "constructorId": "",
                        "constructorName": "",
                    })
                return pd.DataFrame(parsed)
            except Exception as e:
                logger.debug(f"Ergast drivers list {season}: {e}")
    return pd.DataFrame()


async def _get_constructors_list_ergast(season: int) -> pd.DataFrame:
    """Список команд сезона из Ergast. Для избранного до первой гонки."""
    async with _profile_http_session() as session:
        for base in _ERGAST_BASES:
            try:
                data = await _fetch_json(session, f"{base}/{season}/constructors.json?limit=30")
                if not data:
                    continue
                table = data.get("MRData", {}).get("ConstructorTable", {})
                constructors = table.get("Constructors", [])
                if not constructors or str(table.get("season", season)) != str(season):
                    continue
                parsed = []
                for c in constructors:
                    parsed.append({
                        "position": 0,
                        "points": 0.0,
                        "constructorId": c.get("constructorId", ""),
                        "constructorName": c.get("name", ""),
                    })
                return pd.DataFrame(parsed)
            except Exception as e:
                logger.debug(f"Ergast constructors list {season}: {e}")
    return pd.DataFrame()


@cache_result(ttl=300, key_prefix="race_res_v3", is_complete=points_confirmed)
async def _get_race_results_fastf1_async(season: int, round_number: int):
    return await _run_sync(get_race_results_df, season, round_number)


async def get_race_results_async(season: int, round_number: int):
    """Use classified results with points when available; OpenF1 positions are provisional."""
    official = await _get_race_results_fastf1_async(season, round_number)
    if official is not None and not official.empty and "Points" in official and pd.to_numeric(official["Points"], errors="coerce").fillna(0).gt(0).any():
        return official
    published = await formula1_get_race_for_round(season, round_number)
    if published is not None and not published.empty:
        return published
    live = await openf1_get_race_results_live(season, round_number)
    if live is not None and not live.empty:
        live["DataComplete"] = False
    return live


def _complete_sprint_classification(results: pd.DataFrame) -> bool:
    if not points_confirmed(results):
        return False
    identity_columns = ["Abbreviation", "FirstName", "LastName"]
    if len(results) < 10 or not {"Position", *identity_columns}.issubset(results.columns):
        return False
    rows = results.head(22)
    positions = pd.to_numeric(rows["Position"], errors="coerce").sort_values().tolist()
    return positions == list(range(1, len(rows) + 1)) and all(
        valid_classification_identity(row.Abbreviation, f"{row.FirstName} {row.LastName}".strip())
        for row in rows[identity_columns].fillna("").itertuples(index=False)
    )


@cache_result(ttl=86400, key_prefix="sprint_res_v3", is_complete=_complete_sprint_classification)
async def get_sprint_results_async(season: int, round_number: int) -> pd.DataFrame:
    return await _run_sync(get_sprint_results_df, season, round_number)


@cache_result(ttl=600, key_prefix="practice_results_v3")
async def get_practice_results_async(
    season: int,
    round_number: int,
    session_number: int,
    limit: int = 100,
) -> list[dict]:
    openf1_results = await openf1_get_practice_for_round(
        season,
        round_number,
        session_number,
        limit,
    )
    if openf1_results:
        return openf1_results
    official_results = await formula1_get_practice_for_round(
        season,
        round_number,
        session_number,
        limit,
    )
    if official_results:
        return official_results
    return await _run_sync(
        get_practice_results,
        season,
        round_number,
        session_number,
        limit,
    )


@cache_result(ttl=86400, key_prefix="quali_res_v3", is_complete=_complete_qualifying_results)
async def _get_quali_async(season: int, round_number: int, limit: int = 100):
    return await _run_sync(get_qualifying_results, season, round_number, limit)


@cache_result(ttl=86400, key_prefix="sprint_quali_res_v4", is_complete=_complete_qualifying_results)
async def get_sprint_quali_results_async(season: int, round_number: int, limit: int = 100) -> list[dict]:
    fastf1_res = await _run_sync(get_sprint_quali_results, season, round_number, limit)
    if _complete_qualifying_results(fastf1_res, limit):
        return fastf1_res
    try:
        _, openf1_res = await openf1_get_sprint_quali_for_round(season, round_number, limit=limit)
    except Exception:
        logger.exception("OpenF1 sprint qualifying unavailable for %s/%s", season, round_number)
        return fastf1_res
    return openf1_res if _complete_qualifying_results(openf1_res, limit) else fastf1_res or openf1_res


@cache_result(ttl=3600, key_prefix="lat_quali")
async def _get_latest_quali_fastf1_async(season: int, max_round: int | None = None, limit: int = 100):
    return await _run_sync(get_latest_quali_results, season, max_round, limit)


async def _get_latest_quali_async(season: int, max_round: int | None = None, limit: int = 100):
    """Результаты квалификации: OpenF1 (latest или по этапу), при отсутствии — FastF1."""
    round_num, results = await openf1_get_quali_results_live(season, limit=limit)
    if results and (max_round is None or (round_num is not None and round_num <= max_round)):
        return round_num, results
    # Когда session_key=latest не Qualifying — пробуем последний этап с прошедшей квалификацией
    schedule = await get_season_schedule_short_async(season)
    now = datetime.now(timezone.utc)
    passed_quali_rounds = []
    for r in (schedule or []):
        try:
            qutc = r.get("quali_start_utc")
            if qutc:
                qdt = datetime.fromisoformat(qutc)
                if qdt.tzinfo is None:
                    qdt = qdt.replace(tzinfo=timezone.utc)
                if now > qdt and (max_round is None or r["round"] <= max_round):
                    passed_quali_rounds.append(r["round"])
        except Exception:
            continue
    last_quali_round = max(passed_quali_rounds) if passed_quali_rounds else None
    if last_quali_round is not None:
        round_num, results = await openf1_get_quali_for_round(season, last_quali_round, limit=limit)
        if results:
            return round_num, results
    return await _get_latest_quali_fastf1_async(season, max_round, limit)


async def get_event_details_async(season: int, round_number: int):
    return await _run_sync(get_event_details, season, round_number)


async def get_driver_full_name_async(season: int, round_num: int, driver_code: str) -> str:
    """Возвращает полное имя пилота по коду (GivenName FamilyName) или код, если не найден."""
    code_upper = (driver_code or "").upper().strip()
    if not code_upper:
        return driver_code or "?"

    df = await get_driver_standings_async(season, round_num)
    if not df.empty and "driverCode" in df.columns:
        for row in df.itertuples(index=False):
            c = getattr(row, "driverCode", "") or ""
            if str(c).upper() == code_upper:
                given = getattr(row, "givenName", "") or ""
                family = getattr(row, "familyName", "") or ""
                return f"{given} {family}".strip() or code_upper

    results_df = await get_race_results_async(season, round_num)
    if not results_df.empty:
        for row in results_df.itertuples(index=False):
            abbr = str(getattr(row, "Abbreviation", "") or "").upper()
            if abbr == code_upper:
                given = str(getattr(row, "FirstName", "") or "")
                family = str(getattr(row, "LastName", "") or "")
                return f"{given} {family}".strip() or code_upper

    return code_upper


# --- ПРОГРЕВ КЭША --- #

async def warmup_cache(season: int | None = None):
    if season is None:
        season = datetime.now().year

    logger.info(f"🔥 Starting cache warmup for season {season}...")

    schedule = await get_season_schedule_short_async(season)
    if not schedule:
        logger.warning("Warmup failed: Empty schedule.")
        return

    await get_driver_standings_async(season)
    await get_constructor_standings_async(season)

    now = datetime.now().date()
    last_round = None
    for r in schedule:
        try:
            d = _date.fromisoformat(r["date"])
            if d <= now:
                last_round = r["round"]
        except:
            pass

    if last_round:
        logger.info(f"🔥 Warming up results for round {last_round}...")
        await asyncio.gather(
            get_race_results_async(season, last_round),
            _get_latest_quali_async(season, limit=100)
        )

    logger.info("✅ Cache warmup finished.")


# --- КАРТОЧКА ПИЛОТА --- #
async def _resolve_driver_id(code_or_id: str, season: int) -> str | None:
    """Преобразует code (ALO) в driverId (alonso) через список пилотов сезона или общий список."""
    code_upper = code_or_id.strip().upper()
    async with aiohttp.ClientSession() as session:
        for base in _ERGAST_BASES:
            try:
                data = await _fetch_json(session, f"{base}/{season}/drivers.json?limit=50")
                if data:
                    for d in data.get("MRData", {}).get("DriverTable", {}).get("Drivers", []):
                        if d.get("code", "").upper() == code_upper:
                            return d.get("driverId", code_or_id.lower())
                data = await _fetch_json(session, f"{base}/drivers.json?limit=500")
                if data:
                    for d in data.get("MRData", {}).get("DriverTable", {}).get("Drivers", []):
                        if d.get("code", "").upper() == code_upper:
                            return d.get("driverId", code_or_id.lower())
                break
            except Exception:
                continue
    return code_or_id.lower()


async def _fetch_driver_season_results(session: aiohttp.ClientSession, did: str, season: int) -> list:
    """Загружает результаты пилота за конкретный сезон."""
    for base in _ERGAST_BASES:
        try:
            resp_data = await _fetch_json(session, f"{base}/{season}/drivers/{did}/results.json?limit=100")
            if resp_data:
                results = []
                for race in resp_data.get("MRData", {}).get("RaceTable", {}).get("Races", []):
                    for res in race.get("Results", []):
                        results.append({
                            "season": race.get("season"),
                            "fastest_lap_rank": (res.get("FastestLap") or {}).get("rank"),
                            "position": res.get("position"),
                            "positionText": res.get("positionText", ""),
                            "points": float(res.get("points", 0)),
                            "grid": res.get("grid"),
                            "status": res.get("status", ""),
                            "laps": res.get("laps"),
                        })
                if results:
                    return results
        except Exception:
            continue
    return []


async def _fetch_driver_career_results(session: aiohttp.ClientSession, did: str) -> list:
    """Загружает все результаты карьеры пилота."""
    for base in _ERGAST_BASES:
        try:
            offset = 0
            limit = 100
            career = []
            while True:
                resp_data = await _fetch_json(session, f"{base}/drivers/{did}/results.json?limit={limit}&offset={offset}")
                if not resp_data:
                    raise ValueError("Неполная загрузка карьеры пилота")
                mr = resp_data.get("MRData", {})
                total = int(mr.get("total", 0))
                for race in mr.get("RaceTable", {}).get("Races", []):
                    for res in race.get("Results", []):
                        career.append({
                            "season": race.get("season"),
                            "fastest_lap_rank": (res.get("FastestLap") or {}).get("rank"),
                            "position": res.get("position"),
                            "positionText": res.get("positionText", ""),
                            "points": float(res.get("points", 0)),
                            "grid": res.get("grid"),
                            "status": res.get("status", ""),
                            "laps": res.get("laps"),
                        })
                page_size = sum(len(r.get("Results", [])) for r in mr.get("RaceTable", {}).get("Races", []))
                if not page_size and offset < total:
                    raise ValueError("Пустая страница карьеры пилота")
                offset += page_size
                if offset >= total:
                    break
            if career:
                return career
        except Exception:
            continue
    return []


def _wiki_title_from_url(wiki_url: str) -> str:
    if not wiki_url or "wikipedia.org/wiki/" not in wiki_url:
        return ""
    return unquote(wiki_url.split("wiki/", 1)[-1]).replace(" ", "_").split("#", 1)[0]


def _shorten_wiki_bio(text: str, max_chars: int = 900, max_sentences: int = 4) -> str:
    """Оставляет короткое, читаемое вступление без обрыва посреди слова."""
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if not clean:
        return ""
    clean = re.sub(r"^Эта (?:общая )?статья[^.]*\.\s*", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"^(?:О|Об)\s+.*?\s+см\.\s+.*?\.\s*", "", clean, flags=re.IGNORECASE)
    sentences = re.split(r"(?<=[.!?])\s+", clean)
    sentences = [
        sentence for sentence in sentences
        if not (
            sentence.lower().startswith(("эта статья", "эта общая статья"))
            or (
                "см." in sentence.lower()
                and sentence.lower().startswith(("об ", "о "))
            )
        )
    ] or [clean]
    selected: list[str] = []
    for sentence in sentences:
        candidate = " ".join([*selected, sentence]).strip()
        if selected and (len(selected) >= max_sentences or len(candidate) > max_chars):
            break
        selected.append(sentence)
    summary = " ".join(selected).strip() or clean
    if len(summary) <= max_chars:
        return summary
    clipped = summary[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:—-")
    return f"{clipped}…"


def _format_wiki_biography(text: str, max_chars: int = 6000) -> str:
    """Keep a longer introduction with real paragraph boundaries for entrant pages."""
    paragraphs: list[str] = []
    remaining = max_chars
    for paragraph in re.split(r"\n+", text or ""):
        if remaining < 100:
            break
        clean = _shorten_wiki_bio(paragraph, max_chars=remaining, max_sentences=80)
        if not clean:
            continue
        paragraphs.append(clean)
        remaining -= len(clean) + 2
    return "\n\n".join(paragraphs)


def _wiki_image_info(info: dict) -> dict | None:
    """Expose a Commons image only together with its reusable licence and credit."""
    metadata = info.get("extmetadata", {})
    def plain(key: str) -> str:
        value = str((metadata.get(key) or {}).get("value") or "")
        try:
            return re.sub(r"\s+", " ", lxml_html.fromstring(f"<div>{value}</div>").text_content()).strip()
        except Exception:
            return ""
    license_name = plain("LicenseShortName")
    artist = plain("Artist")
    license_url = plain("LicenseUrl")
    if license_url.startswith("//"):
        license_url = f"https:{license_url}"
    url = info.get("thumburl") or info.get("url") or ""
    source_url = info.get("descriptionurl") or ""
    reusable = license_name.lower().startswith(("cc by", "cc0", "public domain", "pd"))
    if not reusable or not artist or urlsplit(url).scheme != "https" or urlsplit(url).hostname not in {"upload.wikimedia.org", "thumb.wikimedia.org"}:
        return None
    if license_name.lower().startswith(("public domain", "pd")) and not license_url:
        license_url = "https://commons.wikimedia.org/wiki/Commons:Public_domain"
    if urlsplit(source_url).scheme != "https" or urlsplit(source_url).hostname != "commons.wikimedia.org" or urlsplit(license_url).scheme != "https":
        return None
    return {"url": url, "source_url": source_url, "author": artist[:400],
            "license": license_name, "license_url": license_url,
            "caption": plain("ImageDescription")[:600],
            "width": info.get("thumbwidth") or info.get("width") or 1200,
            "height": info.get("thumbheight") or info.get("height") or 800}


async def _fetch_biography_image(session: aiohttp.ClientSession, filenames: list[str]) -> dict | None:
    candidates = list(dict.fromkeys(re.sub(r"^(?:File|Image|Файл|Изображение):", "", name, flags=re.I) for name in filenames if isinstance(name, str) and re.search(r"\.(?:jpe?g|png|webp)$", name, re.I)))[:6]
    if not candidates:
        return None
    try:
        async with session.get("https://commons.wikimedia.org/w/api.php", params={
            "action": "query", "format": "json", "formatversion": 2,
            "titles": "|".join(f"File:{name.removeprefix('File:')}" for name in candidates), "prop": "imageinfo",
            "iiprop": "url|size|extmetadata", "iiurlwidth": 1200,
        }, timeout=aiohttp.ClientTimeout(total=5)) as response:
            if response.status != 200:
                return None
            pages = (await response.json()).get("query", {}).get("pages", [])
            by_title = {page.get("title", "").replace("_", " ").casefold(): page for page in pages}
            for name in candidates:
                page = by_title.get(f"File:{name.removeprefix('File:')}".replace("_", " ").casefold(), {})
                images = page.get("imageinfo", [])
                image = _wiki_image_info(images[0]) if images else None
                if image:
                    return image
            return None
    except Exception:
        return None


async def _fetch_wiki_page_profile(
    session: aiohttp.ClientSession,
    title: str,
    language: str,
    include_russian_link: bool = False,
) -> dict:
    if not title:
        return {}
    props = ["extracts", "pageimages", "images"]
    if include_russian_link:
        props.append("langlinks")
    params = {
        "format": "json",
        "formatversion": 2,
        "action": "query",
        "prop": "|".join(props),
        "exintro": 1,
        "explaintext": 1,
        "pithumbsize": 800,
        "piprop": "thumbnail|name",
        "imlimit": 20,
        "redirects": 1,
        "titles": title,
    }
    if include_russian_link:
        params.update({"lllang": "ru", "lllimit": 1})
    try:
        async with session.get(
            f"https://{language}.wikipedia.org/w/api.php",
            params=params,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as response:
            if response.status != 200:
                return {}
            pages = (await response.json()).get("query", {}).get("pages", [])
            if not pages or pages[0].get("missing"):
                return {}
            return pages[0]
    except Exception:
        return {}


async def _fetch_wiki_profile(session: aiohttp.ClientSession, wiki_url: str) -> dict:
    """Короткое русское описание + Wikimedia thumbnail, с fallback на английский."""
    title = _wiki_title_from_url(wiki_url)
    if not title:
        return {}
    english = await _fetch_wiki_page_profile(session, title, "en", include_russian_link=True)
    russian_title = ""
    for link in english.get("langlinks", []) or []:
        if link.get("lang") == "ru" and link.get("title"):
            russian_title = link["title"]
            break
    russian = {}
    if russian_title:
        async with _profile_http_session() as localized_session:
            russian = await _fetch_wiki_page_profile(localized_session, russian_title, "ru")
    preferred = russian if russian.get("extract") else english
    thumbnail = preferred.get("thumbnail", {}) or english.get("thumbnail", {})
    return {
        "bio": _shorten_wiki_bio(preferred.get("extract", "")),
        "biography": _format_wiki_biography(preferred.get("extract", "")),
        "image_titles": [preferred.get("pageimage", ""), *[image.get("title", "") for image in (preferred.get("images") or [])], english.get("pageimage", ""), *[image.get("title", "") for image in (english.get("images") or [])]],
        "photo_url": thumbnail.get("source", "") if isinstance(thumbnail, dict) else "",
        "source_url": (
            f"https://ru.wikipedia.org/wiki/{russian_title.replace(' ', '_')}"
            if russian.get("extract")
            else wiki_url
        ),
    }


async def _fetch_entrant_biography(session: aiohttp.ClientSession, wiki_url: str) -> dict:
    profile = await _fetch_wiki_profile(session, wiki_url)
    return {"text": profile.get("biography") or profile.get("bio", ""),
            "source_url": profile.get("source_url") or wiki_url,
            "image": await _fetch_biography_image(session, profile.get("image_titles", []))}


async def _fetch_wiki_bio(session: aiohttp.ClientSession, wiki_url: str) -> str:
    """Загружает короткую русскую биографию из Wikipedia."""
    return (await _fetch_wiki_profile(session, wiki_url)).get("bio", "")


def _as_openf1_drivers_list(payload: Any) -> list[dict]:
    """OpenF1 иногда возвращает dict с detail вместо списка (например во время live-сессии)."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


async def _fetch_wiki_thumbnail(session: aiohttp.ClientSession, wiki_url: str) -> str:
    """Возвращает thumbnail URL из Wikipedia по ссылке страницы пилота."""
    return (await _fetch_wiki_profile(session, wiki_url)).get("photo_url", "")


def _extract_team_principal_from_html(parsed_html: str) -> dict:
    """Извлекает первого руководителя из строки Team principal(s) инфобокса."""
    if not parsed_html:
        return {}
    try:
        document = lxml_html.fromstring(parsed_html)
    except Exception:
        return {}
    for row in document.xpath("//table[contains(concat(' ', normalize-space(@class), ' '), ' infobox ')]//tr"):
        headers = row.xpath("./th")
        cells = row.xpath("./td")
        if not headers or not cells:
            continue
        label = re.sub(r"\s+", " ", headers[0].text_content()).strip().lower()
        if "team principal" not in label and label not in {"principal", "principals"}:
            continue
        for link in cells[0].xpath(".//a[@href]"):
            href = (link.get("href") or "").strip()
            name = re.sub(r"\s+", " ", link.text_content()).strip()
            if not name or not href or href.startswith("#") or "File:" in href:
                continue
            if href.startswith("./"):
                page_title = href[2:].split("#", 1)[0]
            elif "/wiki/" in href:
                page_title = href.split("/wiki/", 1)[1].split("#", 1)[0]
            else:
                continue
            if page_title and ":" not in page_title:
                return {"name": name, "page_title": unquote(page_title)}
    return {}


async def _fetch_team_principal(
    session: aiohttp.ClientSession,
    team_wiki_url: str,
    team_name: str,
) -> dict | None:
    """Парсит актуального team principal и возвращает карточку только с валидным фото."""
    title = _wiki_title_from_url(team_wiki_url)
    if not title:
        return None
    try:
        async with session.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "format": "json",
                "formatversion": 2,
                "action": "parse",
                "page": title,
                "prop": "text",
                "redirects": 1,
            },
            timeout=aiohttp.ClientTimeout(total=10),
        ) as response:
            if response.status != 200:
                return None
            parsed = (await response.json()).get("parse", {}).get("text", "")
            if isinstance(parsed, dict):
                parsed = parsed.get("*", "")
    except Exception:
        return None
    principal = _extract_team_principal_from_html(parsed)
    if not principal:
        return None
    principal_url = f"https://en.wikipedia.org/wiki/{principal['page_title'].replace(' ', '_')}"
    # Wikimedia иногда закрывает повторный Action API запрос на том же keep-alive соединении.
    async with _profile_http_session() as profile_session:
        profile = await _fetch_wiki_profile(profile_session, principal_url)
    if not profile.get("photo_url"):
        return None
    return {
        "id": re.sub(r"[^a-z0-9]+", "-", principal["page_title"].lower()).strip("-"),
        "name": principal["name"],
        "role": "Руководитель команды",
        "team_name": team_name,
        "photo_url": profile["photo_url"],
        "bio": profile.get("bio", ""),
        "url": profile.get("source_url") or principal_url,
    }


async def _fetch_driver_headshot(session: aiohttp.ClientSession, code_match: str, season: int) -> str:
    """Загружает URL headshot из OpenF1. Пропускает старые сезоны (до 2023)."""
    if not code_match or season < 2023:
        return ""
    try:
        async with budgeted_get(
            session, "https://api.openf1.org/v1/drivers?session_key=latest",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as oresp:
            if oresp.status == 200:
                for d in _as_openf1_drivers_list(await oresp.json()):
                    if d.get("name_acronym", "").upper() == code_match:
                        url = d.get("headshot_url") or ""
                        if url:
                            return url
        async with budgeted_get(
            session, "https://api.openf1.org/v1/drivers",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as oresp2:
            if oresp2.status == 200:
                for d in _as_openf1_drivers_list(await oresp2.json()):
                    if d.get("name_acronym", "").upper() == code_match:
                        url = d.get("headshot_url") or ""
                        if url:
                            return url
    except Exception:
        pass
    return ""


async def _driver_sprint_stats(session, did: str, code: str, season: int):
    """Use the driver's official sprint scores. A missing feed is not a zero."""
    stats = dict.fromkeys(("sprint_races", "sprint_points", "sprint_wins",
                           "sprint_podiums", "sprint_top10s", "sprint_poles"))
    if season < 2021:
        return dict.fromkeys(stats, 0)
    data = await _try_bases(session, f"/{season}/drivers/{did}/sprint.json?limit=100")
    mr = data.get("MRData") if isinstance(data, dict) else None
    table = mr.get("RaceTable") if isinstance(mr, dict) else None
    if not isinstance(table, dict):
        return stats
    races = table.get("Races")
    if (not isinstance(races, list) or str(table.get("season", season)) != str(season)
            or str(mr.get("total", len(races))) != str(len(races))):
        return stats
    if not races:
        return dict.fromkeys(stats, 0)
    scores, places, rounds = [], [], set()
    for race in races:
        if not isinstance(race, dict) or str(race.get("season", season)) != str(season):
            return stats
        results = race.get("SprintResults") or []
        if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
            return stats
        row = results[0]
        driver = row.get("Driver", {})
        if not isinstance(driver, dict) or driver.get("driverId", did) != did:
            return stats
        scores.append(finite_number(row.get("points")))
        places.append(finite_number(row.get("position")))
        if str(race.get("round", "")).isdigit():
            number = int(race["round"])
            if number in rounds:
                return stats
            rounds.add(number)
    stats["sprint_races"] = len(races)
    if None not in scores:
        stats["sprint_points"] = sum(scores)
    if all(place and place > 0 and place.is_integer() for place in places):
        stats["sprint_wins"] = places.count(1)
        stats["sprint_podiums"] = sum(place <= 3 for place in places)
        stats["sprint_top10s"] = sum(place <= 10 for place in places)

    # Grid penalties can change the order. Only explicit qualifying P1s count.
    if season >= 2023 and code and len(rounds) == len(races):
        slots = asyncio.Semaphore(2)

        async def sprint_pole(round_num):
            async with slots:
                rows = await get_sprint_quali_results_async(season, round_num, limit=100)
                return confirmed_positions((row.get("position"), row.get("driver")) for row in rows).get(1)

        try:
            async with asyncio.timeout(5):
                poles = await asyncio.gather(*(sprint_pole(rn) for rn in sorted(rounds)), return_exceptions=True)
            if all(isinstance(pole, str) for pole in poles):
                stats["sprint_poles"] = poles.count(code)
        except TimeoutError:
            pass
    return stats


def _fastest_laps(results):
    ranks = [finite_number(row.get("fastest_lap_rank")) for row in results]
    if not ranks or not all(rank is not None and rank >= 0 and rank.is_integer() for rank in ranks):
        return None
    return ranks.count(1)


@cache_result(ttl=3600, key_prefix="driver_details_v11",
              is_complete=lambda result: result["season_stats"]["sprint_points"] is not None)
async def get_driver_details_async(driver_id: str, season: int, code: str | None = None):
    """
    Получает профиль пилота, статистику сезона и карьеры из Ergast/Jolpica API.
    driver_id: ergast driverId (например alonso) или code (ALO).
    code: опционально, для разрешения когда driver_id — номер из OpenF1.
    """
    did = driver_id.strip().lower()
    resolve_code = (code or driver_id).strip().upper()
    if (len(did) == 3 and did == did.upper().lower()) or did.isdigit():
        resolved = await _resolve_driver_id(resolve_code, season)
        if resolved and not resolved.isdigit():
            did = resolved

    async with _profile_http_session() as session:
        # 1. Информация о пилоте (обязательно первым — нужны wiki_url, code)
        data = await _try_bases(session, f"/drivers/{did}.json")
        driver_info = None
        if data:
            drivers = data.get("MRData", {}).get("DriverTable", {}).get("Drivers", [])
            if drivers:
                driver_info = drivers[0]
        if not driver_info:
            return None

        wiki_url = driver_info.get("url", "")
        code_match = driver_info.get("code", "").upper()

        # 2. Параллельная загрузка: сезон, карьера, биография, headshot, standings
        (
            season_results,
            sprint_stats,
            career_results,
            biography,
            headshot_url,
            standings_df,
        ) = await asyncio.gather(
            _fetch_driver_season_results(session, did, season),
            _driver_sprint_stats(session, did, code_match, season),
            _fetch_driver_career_results(session, did),
            _fetch_entrant_biography(session, wiki_url),
            _fetch_driver_headshot(session, code_match, season),
            get_driver_standings_async(season, None),
        )
        if not headshot_url:
            headshot_url = await _fetch_wiki_thumbnail(session, wiki_url)

    # Если season_results пусто, но career_results загружен — извлечём
    if not season_results and career_results:
        season_results = [r for r in career_results if r.get("season") == str(season)]

    # Career stats
    gp_entered = len(career_results)
    career_points = sum(r["points"] for r in career_results)
    podiums = sum(1 for r in career_results if r.get("position") in ("1", "2", "3"))
    poles = sum(1 for r in career_results if r.get("grid") == "1")
    dnfs = sum(1 for r in career_results if r.get("positionText") in ("R", "D", "W", "F", "N", "E", "EX"))

    # Season stats
    season_gp = len(season_results)
    season_points = sum(r["points"] for r in season_results)
    season_wins = sum(1 for r in season_results if r.get("position") == "1")
    season_podiums = sum(1 for r in season_results if r.get("position") in ("1", "2", "3"))
    season_poles = sum(1 for r in season_results if r.get("grid") == "1")
    season_dnfs = sum(1 for r in season_results if r.get("positionText") in ("R", "D", "W", "F", "N", "E", "EX"))

    # Official season total includes sprint points; GP points remain separate.
    standings_points = None
    season_pos = None
    if not standings_df.empty and not standings_df.attrs.get("preseason") and "driverCode" in standings_df.columns:
        for row in standings_df.itertuples(index=False):
            row_code = getattr(row, "driverCode", "") or (getattr(row, "familyName", "")[:3].upper() if getattr(row, "familyName", "") else "")
            if getattr(row, "driverId", "") == did or (row_code and str(row_code).upper() == driver_info.get("code", "").upper()):
                season_pos = getattr(row, "position", 0) or None
                standings_points = finite_number(getattr(row, "points", None))
                break

    # World championships
    driver_seasons = sorted(set(r.get("season") for r in career_results
                                if r.get("season") and int(r["season"]) < datetime.now().year), reverse=True)
    world_championships = await _count_driver_championships(did, driver_seasons)

    return {
        "driverId": driver_info.get("driverId"),
        "code": driver_info.get("code", ""),
        "givenName": driver_info.get("givenName", ""),
        "familyName": driver_info.get("familyName", ""),
        "permanentNumber": str(driver_info.get("permanentNumber", "")) if driver_info.get("permanentNumber") else "",
        "dateOfBirth": driver_info.get("dateOfBirth", ""),
        "nationality": driver_info.get("nationality", ""),
        "url": wiki_url,
        "bio": biography.get("text", ""),
        "biography_image": biography.get("image"),
        "biography_source_url": biography.get("source_url") or wiki_url,
        "headshot_url": headshot_url,
        "season": season,
        "season_stats": {
            "position": season_pos,
            "points": standings_points,
            "grand_prix_races": season_gp,
            "grand_prix_points": season_points,
            "grand_prix_wins": season_wins,
            "grand_prix_podiums": season_podiums,
            "grand_prix_poles": season_poles,
            "grand_prix_top10s": sum(1 for r in season_results if r.get("position") and r["position"].isdigit() and int(r["position"]) <= 10),
            "fastest_laps": _fastest_laps(season_results),
            "dnfs": season_dnfs,
            **sprint_stats,
        },
        "career_stats": {
            "available": bool(career_results),
            "grand_prix_entered": gp_entered,
            "career_points": career_points,
            "highest_race_finish": _highest_finish(career_results),
            "podiums": podiums,
            "highest_grid": _highest_grid(career_results),
            "pole_positions": poles,
            "world_championships": world_championships,
            "dnfs": dnfs,
        },
    }


# Фоллбэк: известные чемпионы мира (driverId -> кол-во титулов), когда API не возвращает данные
async def _count_driver_championships(driver_id: str, seasons: list[str]) -> int:
    from app.services.driver_champions import DRIVER_TITLES
    from app.services.standings_history import count_titles
    fallback = {key: len(years) for key, (_, _, years) in DRIVER_TITLES.items()}
    return await count_titles("drivers", driver_id, seasons, fallback)


def _highest_finish(results: list) -> dict:
    """Возвращает {'position': 1, 'count': 5} для лучшего финиша."""
    positions = [int(r["position"]) for r in results if r.get("position") and str(r["position"]).isdigit()]
    if not positions:
        return {"position": "-", "count": 0}
    best = min(positions)
    count = sum(1 for r in results if r.get("position") == str(best))
    return {"position": best, "count": count}


def _highest_grid(results: list) -> dict:
    """Возвращает {'position': 1, 'count': 2} для лучшей позиции на старте."""
    grids = [int(r["grid"]) for r in results if r.get("grid") and str(r["grid"]).isdigit() and int(r["grid"]) > 0]
    if not grids:
        return {"position": "-", "count": 0}
    best = min(grids)
    count = grids.count(best)
    return {"position": best, "count": count}


# ISO 3 country_code (OpenF1) -> nationality строка для флагов (Ergast-совместимый формат)
COUNTRY_CODE_TO_NATIONALITY: dict[str, str] = {
    "GBR": "British",
    "NED": "Dutch",
    "FRA": "French",
    "ESP": "Spanish",
    "AUS": "Australian",
    "MON": "Monegasque",
    "MEX": "Mexican",
    "CAN": "Canadian",
    "JPN": "Japanese",
    "GER": "German",
    "ITA": "Italian",
    "USA": "American",
    "SUI": "Swiss",
    "DEN": "Danish",
    "THA": "Thai",
    "FIN": "Finnish",
    "CHN": "Chinese",
    "BRA": "Brazilian",
    "AUT": "Austrian",
    "BEL": "Belgian",
    "POL": "Polish",
    "RUS": "Russian",
    "SWE": "Swedish",
    "IRL": "Irish",
    "POR": "Portuguese",
    "HUN": "Hungarian",
    "ZAF": "South African",
    "IND": "Indian",
    "ARG": "Argentine",
    "NZL": "New Zealander",
}

# Маппинг OpenF1/альтернативных ID команд на Ergast constructorId
CONSTRUCTOR_ID_MAP = {
    "haas_f1_team": "haas",
    "red_bull_racing": "red_bull",
    "racing_bulls": "rb",
    "rb_f1_team": "rb",
    "alphatauri": "rb",  # Racing Bulls — преемник AlphaTauri
    "scuderia_ferrari": "ferrari",
    "scuderia_ferrari_f1": "ferrari",
    "alpine_f1_team": "alpine",
    "mercedes_amg": "mercedes",
    "mercedes_amg_f1": "mercedes",
    "alfa_romeo": "alfa",
    "alfaromeo": "alfa",
    "sauber": "sauber",
    "stake_f1_team": "sauber",
    "stake_f1_team_kick_sauber": "sauber",
    "kick_sauber": "sauber",
    "williams_racing": "williams",
}


async def _get_constructor_drivers_fallback(
    session: aiohttp.ClientSession,
    cid: str,
    season: int,
    constructor_info: dict | None,
) -> list:
    """Фоллбэк: пилоты из driver standings или OpenF1, когда Ergast не вернул данных."""
    # 1. Пробуем driver standings за сезон (если есть данные)
    for ergast_base in _ERGAST_BASES:
        try:
            async with budgeted_get(session, f"{ergast_base}/{season}/driverStandings.json?limit=50") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    lists = data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
                    if lists:
                        result = []
                        last_list = lists[-1]
                        for ds in last_list.get("DriverStandings", []):
                            for c in ds.get("Constructors", []):
                                if c.get("constructorId", "").lower() == cid:
                                    dr = ds.get("Driver", {})
                                    result.append({
                                        "driverId": dr.get("driverId", ""),
                                        "code": dr.get("code", ""),
                                        "givenName": dr.get("givenName", ""),
                                        "familyName": dr.get("familyName", ""),
                                        "permanentNumber": str(dr.get("permanentNumber", "")) if dr.get("permanentNumber") else "",
                                        "nationality": dr.get("nationality", ""),
                                    "url": dr.get("url", ""),
                                    })
                                    break
                        if result:
                            return result
        except Exception:
            pass

    # 2. Из результатов гонок
    for ergast_base in _ERGAST_BASES:
        try:
            async with budgeted_get(session, f"{ergast_base}/{season}/constructors/{cid}/results.json?limit=100") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    races = data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                    seen_driver_ids = set()
                    result = []
                    for race in races:
                        for res in race.get("Results", []):
                            dr = res.get("Driver", {})
                            did = dr.get("driverId", "")
                            if did and did not in seen_driver_ids:
                                seen_driver_ids.add(did)
                                nat = dr.get("nationality") or ""
                                result.append({
                                    "driverId": did,
                                    "code": dr.get("code", ""),
                                    "givenName": dr.get("givenName", ""),
                                    "familyName": dr.get("familyName", ""),
                                    "permanentNumber": str(dr.get("permanentNumber", "")) if dr.get("permanentNumber") else "",
                                    "nationality": str(nat).strip() if nat else "",
                                    "url": dr.get("url", ""),
                                })
                    if result:
                        return result
        except Exception:
            pass

    # 3. OpenF1: ТОЛЬКО для текущего/будущего сезона (session_key=latest = нынешний состав)
    current_year = datetime.now().year
    if season < current_year:
        return []  # Не подставлять пилотов нынешнего сезона за прошлые годы

    cid_to_openf1 = {
        "alpine": ["alpine"],
        "haas": ["haas", "haas f1 team"],
        "aston_martin": ["aston martin"],
        "ferrari": ["ferrari"],
        "mercedes": ["mercedes"],
        "mclaren": ["mclaren"],
        "red_bull": ["red bull", "red bull racing"],
        "rb": ["rb", "racing bulls", "rb f1 team", "alphatauri"],
        "williams": ["williams"],
        "audi": ["audi"],
        "cadillac": ["cadillac"],
    }
    openf1_names = cid_to_openf1.get(cid, [])
    if constructor_info and constructor_info.get("name"):
        cname = constructor_info.get("name", "").lower()
        if cname and cname not in openf1_names:
            openf1_names = openf1_names + [cname]

    try:
        async with budgeted_get(session, "https://api.openf1.org/v1/drivers?session_key=latest") as resp:
            if resp.status != 200:
                return []
            drivers_o = await resp.json()
            # Резолв code -> driverId и nationality из Ergast (пробуем обе базы)
            code_to_driver_id: dict[str, str] = {}
            code_to_nationality: dict[str, str] = {}
            for ergast_base in _ERGAST_BASES:
                try:
                    async with budgeted_get(session, f"{ergast_base}/{season}/drivers.json?limit=50") as eresp:
                        if eresp.status == 200:
                            edata = await eresp.json()
                            for dr in edata.get("MRData", {}).get("DriverTable", {}).get("Drivers", []):
                                c = (dr.get("code") or "").upper()
                                if c:
                                    code_to_driver_id[c] = dr.get("driverId", "")
                                    code_to_nationality[c] = dr.get("nationality", "")
                    async with budgeted_get(session, f"{ergast_base}/drivers.json?limit=500") as eresp:
                        if eresp.status == 200:
                            edata = await eresp.json()
                            for dr in edata.get("MRData", {}).get("DriverTable", {}).get("Drivers", []):
                                c = (dr.get("code") or "").upper()
                                if c and c not in code_to_nationality:
                                    code_to_driver_id.setdefault(c, dr.get("driverId", ""))
                                    code_to_nationality[c] = dr.get("nationality", "")
                    break
                except Exception:
                    pass

            result = []
            for d in drivers_o:
                team = (d.get("team_name") or "").lower()
                if not team:
                    continue
                matched = any(t in team or team in t for t in openf1_names) or any(
                    t.replace(" ", "") in team.replace(" ", "") for t in openf1_names
                )
                if not matched:
                    continue
                code = d.get("name_acronym", "") or ""
                driver_id = code_to_driver_id.get(code.upper(), code.lower()) if code else ""
                nationality = code_to_nationality.get(code.upper(), "") if code else ""
                full = d.get("full_name", "Unknown")
                parts = full.split(" ", 1)
                given = parts[0] if parts else ""
                family = parts[1] if len(parts) > 1 else full
                result.append({
                    "driverId": driver_id or code.lower(),
                    "code": code,
                    "givenName": given,
                    "familyName": family,
                    "permanentNumber": str(d.get("driver_number", "")),
                    "nationality": nationality,
                    "headshot_url": d.get("headshot_url", "") or "",
                })
            # Убираем дубли по driver_number (один пилот — одна запись)
            by_num = {}
            for r in result:
                key = r.get("permanentNumber") or r.get("code")
                if key and key not in by_num:
                    by_num[key] = r
            return list(by_num.values()) if by_num else result
    except Exception:
        pass
    return []


# Ergast-подобные API (пробуем по очереди при сбоях)
_ERGAST_BASES = [
    "https://api.jolpi.ca/ergast/f1",
    "https://ergast.com/api/f1",
]


async def _fetch_json(session: aiohttp.ClientSession, url: str, timeout: float = 30.0) -> dict | None:
    """Запрос JSON с таймаутом. Возвращает None при ошибке."""
    try:
        async with budgeted_get(session, url, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            if resp.status == 200:
                return await resp.json()
    except Exception as e:
        logger.debug(f"Fetch failed for {url[:60]}...: {e}")
    return None


async def _try_bases(session: aiohttp.ClientSession, path: str) -> dict | None:
    """Пробует запрос к каждому API-base по очереди."""
    for base in _ERGAST_BASES:
        data = await _fetch_json(session, f"{base}{path}")
        if data:
            return data
    return None


# --- Вспомогательные загрузчики для конструкторов --- #

async def _fetch_constructor_season_results(session: aiohttp.ClientSession, cid: str, season: int) -> tuple[list, int]:
    """Загружает результаты конструктора за сезон. Возвращает (results, race_count)."""
    for base in _ERGAST_BASES:
        try:
            resp_data = await _fetch_json(session, f"{base}/{season}/constructors/{cid}/results.json?limit=100")
            if resp_data:
                races = resp_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                results = []
                for race in races:
                    for res in race.get("Results", []):
                        results.append({
                            "season": race.get("season"),
                            "position": res.get("position"),
                            "positionText": res.get("positionText", ""),
                            "points": float(res.get("points", 0)),
                            "grid": res.get("grid"),
                        })
                if results:
                    return results, len(races)
        except Exception:
            continue
    return [], 0


async def _fetch_constructor_career_results(session: aiohttp.ClientSession, cid: str) -> list:
    """Загружает все результаты карьеры конструктора."""
    for base in _ERGAST_BASES:
        try:
            offset = 0
            limit = 100
            career = []
            while True:
                resp_data = await _fetch_json(session, f"{base}/constructors/{cid}/results.json?limit={limit}&offset={offset}")
                if not resp_data:
                    raise ValueError("Неполная загрузка карьеры конструктора")
                mr = resp_data.get("MRData", {})
                total = int(mr.get("total", 0))
                for race in mr.get("RaceTable", {}).get("Races", []):
                    for res in race.get("Results", []):
                        career.append({
                            "season": race.get("season"),
                            "round": race.get("round"),
                            "position": res.get("position"),
                            "positionText": res.get("positionText", ""),
                            "points": float(res.get("points", 0)),
                            "grid": res.get("grid"),
                        })
                page_size = sum(len(r.get("Results", [])) for r in mr.get("RaceTable", {}).get("Races", []))
                if not page_size and offset < total:
                    raise ValueError("Пустая страница карьеры конструктора")
                offset += page_size
                if offset >= total:
                    break
            if career:
                return career
        except Exception:
            continue
    return []


async def _fetch_constructor_drivers(session: aiohttp.ClientSession, cid: str, season: int, constructor_info: dict) -> list:
    """Загружает пилотов конструктора за сезон с fallback."""
    drivers = []
    for base in _ERGAST_BASES:
        ddata = await _fetch_json(session, f"{base}/{season}/constructors/{cid}/drivers.json")
        if ddata:
            for d in ddata.get("MRData", {}).get("DriverTable", {}).get("Drivers", []):
                nat = d.get("nationality") or ""
                drivers.append({
                    "driverId": d.get("driverId"),
                    "code": d.get("code", ""),
                    "givenName": d.get("givenName", ""),
                    "familyName": d.get("familyName", ""),
                    "permanentNumber": str(d.get("permanentNumber", "")) if d.get("permanentNumber") else "",
                    "nationality": str(nat).strip() if nat else "",
                    "url": d.get("url", ""),
                })
            break
    if not drivers:
        drivers = await _get_constructor_drivers_fallback(session, cid, season, constructor_info)
    return drivers


async def _fill_drivers_headshots(session: aiohttp.ClientSession, season_drivers: list, season: int) -> set[str]:
    """Дополняет пилотов headshot и nationality из OpenF1 (только для сезонов >= 2023)."""
    if not season_drivers or season < 2023:
        for sd in season_drivers:
            sd.setdefault("headshot_url", "")
        return set()

    current_codes: set[str] = set()

    def _apply(drivers_o: list, mark_current: bool = False) -> None:
        for sd in season_drivers:
            code = sd.get("code", "").upper()
            for d in drivers_o:
                if d.get("name_acronym", "").upper() == code:
                    if mark_current and code:
                        current_codes.add(code)
                    url = d.get("headshot_url") or ""
                    if url and not sd.get("headshot_url"):
                        sd["headshot_url"] = url
                    if not sd.get("nationality"):
                        cc = (d.get("country_code") or "").upper()
                        if cc and cc in COUNTRY_CODE_TO_NATIONALITY:
                            sd["nationality"] = COUNTRY_CODE_TO_NATIONALITY[cc]
                    break

    try:
        async with budgeted_get(
            session, "https://api.openf1.org/v1/drivers?session_key=latest",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as oresp:
            if oresp.status == 200:
                _apply(_as_openf1_drivers_list(await oresp.json()), mark_current=True)
        missing = any(not sd.get("headshot_url") or not sd.get("nationality") for sd in season_drivers)
        if missing:
            async with budgeted_get(
                session, "https://api.openf1.org/v1/drivers",
                timeout=aiohttp.ClientTimeout(total=10),
            ) as oresp2:
                if oresp2.status == 200:
                    _apply(_as_openf1_drivers_list(await oresp2.json()))
    except Exception:
        pass

    for sd in season_drivers:
        if sd.get("headshot_url"):
            continue
        wiki_url = sd.get("url", "")
        thumb = await _fetch_wiki_thumbnail(session, wiki_url)
        if thumb:
            sd["headshot_url"] = thumb

    # Nationality fallback из Ergast
    missing_nat = [sd for sd in season_drivers if not (sd.get("nationality") or "").strip()]
    if missing_nat:
        for base in _ERGAST_BASES:
            try:
                data = await _fetch_json(session, f"{base}/drivers.json?limit=500")
                if data:
                    code_to_nat = {}
                    for dr in data.get("MRData", {}).get("DriverTable", {}).get("Drivers", []):
                        c = (dr.get("code") or "").upper()
                        n = (dr.get("nationality") or "").strip()
                        if c and n:
                            code_to_nat[c] = n
                    for sd in missing_nat:
                        sd["nationality"] = code_to_nat.get((sd.get("code") or "").upper(), "")
                    break
            except Exception:
                continue

    for sd in season_drivers:
        sd.setdefault("headshot_url", "")
        sd["nationality"] = (sd.get("nationality") or "").strip()
    return current_codes


def _constructor_season_metrics(results: list[dict]) -> dict:
    unclassified_codes = {"R", "D", "W", "F", "N", "E", "EX"}
    statuses = [str(row.get("positionText") or "") for row in results]
    statuses_known = all(status.isdigit() or status in unclassified_codes for status in statuses)
    classified = [row for row in results if str(row.get("positionText") or "").isdigit()]
    return {
        "grand_prix_entries": len(results),
        "grand_prix_points_finishes": sum(1 for row in results if row.get("points", 0) > 0),
        "grand_prix_unclassified": sum(status in unclassified_codes for status in statuses) if statuses_known else None,
        "highest_race_finish": _highest_finish(classified) if statuses_known else {"position": "-", "count": 0},
        "highest_grid": _highest_grid(results),
    }


# --- КАРТОЧКА КОНСТРУКТОРА --- #
@cache_result(ttl=3600, key_prefix="constructor_details_v20")
async def get_constructor_details_async(constructor_id: str, season: int):
    """Профиль команды: название, лого, статистика сезона и карьеры, биография."""
    cid = constructor_id.strip().lower().replace(" ", "_")
    cid = CONSTRUCTOR_ID_MAP.get(cid, cid)

    async with _profile_http_session() as session:
        # 1. Конструктор (обязательно первым)
        data = await _try_bases(session, f"/constructors/{cid}.json")
        constructor_info = None
        if data:
            constructors = data.get("MRData", {}).get("ConstructorTable", {}).get("Constructors", [])
            if constructors:
                constructor_info = constructors[0]
        if not constructor_info:
            return None

        wiki_url = constructor_info.get("url", "")

        # 2. Параллельная загрузка: сезон, карьера, пилоты, биография, standings
        (
            (season_results, season_race_count),
            career_results,
            season_drivers,
            biography,
            principal,
            standings_df,
        ) = await asyncio.gather(
            _fetch_constructor_season_results(session, cid, season),
            _fetch_constructor_career_results(session, cid),
            _fetch_constructor_drivers(session, cid, season, constructor_info),
            _fetch_entrant_biography(session, wiki_url),
            _fetch_team_principal(session, wiki_url, constructor_info.get("name", "")),
            get_constructor_standings_async(season),
        )

        # Если season_results пусто — извлечём из career_results
        if not season_results and career_results:
            season_results = [r for r in career_results if r.get("season") == str(season)]

        # 3. Дополнение headshot/nationality (зависит от season_drivers)
        current_codes = await _fill_drivers_headshots(session, season_drivers, season)
        if season >= datetime.now().year and len(current_codes) >= 2:
            current_drivers = [d for d in season_drivers if (d.get("code") or "").upper() in current_codes]
            season_drivers = current_drivers[:2]
        else:
            season_drivers = season_drivers[:2]

    # Career stats
    gp_entered = len(career_results)
    career_points = sum(r["points"] for r in career_results)
    podiums = sum(1 for r in career_results if r.get("position") in ("1", "2", "3"))
    poles = sum(1 for r in career_results if r.get("grid") == "1")

    season_pos: int | str = 0
    standings_points = None
    if not standings_df.empty:
        for row in standings_df.itertuples(index=False):
            row_cid = getattr(row, "constructorId", "")
            if str(row_cid).lower() == cid:
                season_pos = getattr(row, "position", 0)
                raw_points = getattr(row, "points", None)
                if raw_points is not None and pd.notna(raw_points):
                    standings_points = float(raw_points)
                break

    constructor_seasons = sorted(set(r.get("season") for r in career_results if r.get("season")), reverse=True)
    world_championships = await _count_constructor_championships(cid, constructor_seasons)

    return {
        "constructorId": constructor_info.get("constructorId"),
        "name": constructor_info.get("name", ""),
        "nationality": constructor_info.get("nationality", ""),
        "url": wiki_url,
        "bio": biography.get("text", ""),
        "biography_image": biography.get("image"),
        "biography_source_url": biography.get("source_url") or wiki_url,
        "drivers": season_drivers,
        "principal": principal,
        "season": season,
        "season_stats": {
            **_constructor_season_metrics(season_results),
            "position": season_pos,
            "points": standings_points if standings_points is not None else sum(r["points"] for r in season_results),
            "points_source": "standings" if standings_points is not None else "grand_prix",
            "grand_prix_points": sum(r["points"] for r in season_results),
            "standings_round": standings_df.attrs.get("round"),
            "grand_prix_races": season_race_count if season_race_count else len(season_results),
            "grand_prix_wins": sum(1 for r in season_results if r.get("position") == "1"),
            "grand_prix_podiums": sum(1 for r in season_results if r.get("position") in ("1", "2", "3")),
            "grand_prix_poles": sum(1 for r in season_results if r.get("grid") == "1"),
        },
        "career_stats": {
            "available": bool(career_results),
            "grand_prix_entered": gp_entered,
            "grand_prix_events": len({(r["season"], r["round"]) for r in career_results if r.get("season") and r.get("round")}) or None,
            "career_points": career_points,
            "highest_race_finish": _highest_finish(career_results),
            "podiums": podiums,
            "pole_positions": poles,
            "world_championships": world_championships,
        },
    }


# Фоллбэк: известные чемпионы конструкторов (constructorId -> титулы)
CONSTRUCTOR_CHAMPIONSHIPS_FALLBACK: dict[str, int] = {
    "ferrari": 16,
    "williams": 9,
    "mclaren": 8,
    "mercedes": 8,
    "lotus": 7,
    "red_bull": 6,
    "cooper": 2,
    "brawn": 1,
    "benetton": 1,
    "renault": 2,
    "tyrrell": 1,
}


async def _count_constructor_championships(constructor_id: str, seasons: list[str]) -> int:
    from app.services.standings_history import count_titles
    return await count_titles("constructors", constructor_id, seasons, CONSTRUCTOR_CHAMPIONSHIPS_FALLBACK)


# --- СРАВНЕНИЕ ПИЛОТОВ --- #
@cache_result(ttl=3600, key_prefix="compare_drivers")
async def get_drivers_comparison_async(season: int, d1: str, d2: str):
    """
    Заглушка для сравнения пилотов.
    """
    return {
        "season": season,
        "driver1": d1,
        "driver2": d2,
        "message": "Раздел в разработке"
    }

# --- РЕЗУЛЬТАТЫ ТЕСТОВ --- #
@cache_result(ttl=3600, key_prefix="testing_res")
async def get_testing_schedule_async(season: int) -> list[dict]:
    if season not in calendars.PUBLISHED:
        return []
    return calendars.testing_days(await _run_sync(calendars.calendar, season))


async def get_testing_results_async(season: int, round_number: int):
    """Resolve the timed classification for one completed testing day, never a GP."""
    event = next((day for day in await get_testing_schedule_async(season)
                  if day["testing_day"] == round_number), None)
    if not event or event["is_cancelled"] or datetime.now(timezone.utc) < datetime.fromisoformat(event["race_end_utc"]):
        return pd.DataFrame(), ""
    key = event["session_key"]
    results = await _openf1_get("session_result", session_key=key)

    def belongs(row):
        return (isinstance(row, dict) and row.get("session_key") == key
                and row.get("meeting_key") == event["meeting_key"])

    if not isinstance(results, list) or not all(map(belongs, results)):
        return pd.DataFrame(), ""
    timed = {}
    for row in results:
        pos = row.get("position")
        if pos is None or row.get("dsq") or row.get("dns"):
            continue
        seconds = finite_number(row.get("duration"))
        number = row.get("driver_number")
        if (type(pos) is not int or pos < 1 or pos in timed or type(number) is not int or number <= 0
                or seconds is None or not 0 < seconds < 86400):
            return pd.DataFrame(), ""
        timed[pos] = (number, seconds)
    if len(timed) < 3 or set(timed) != set(range(1, len(timed) + 1)):
        return pd.DataFrame(), ""
    ordered = [timed[pos] for pos in sorted(timed)]
    if (len({number for number, _ in ordered}) != len(ordered)
            or any(a[1] > b[1] for a, b in zip(ordered, ordered[1:]))):
        return pd.DataFrame(), ""
    drivers = await _openf1_get("drivers", session_key=key)
    if not isinstance(drivers, list):
        return pd.DataFrame(), ""
    codes = {}
    for driver in drivers:
        if not belongs(driver) or type(driver.get("driver_number")) is not int:
            continue
        number = driver["driver_number"]
        code = str(driver.get("name_acronym") or "").strip().upper()
        if number in codes and codes[number] != code:
            return pd.DataFrame(), ""
        codes[number] = code
    podium = [codes.get(number, "") for number, _ in ordered[:3]]
    if len(set(podium)) != 3 or not all(re.fullmatch(r"[A-Z]{3}", code) for code in podium):
        return pd.DataFrame(), ""
    return pd.DataFrame([{"Abbreviation": codes[number], "Time": pd.Timedelta(seconds=seconds)}
                         for number, seconds in ordered if codes.get(number)]), event["event_name"]
