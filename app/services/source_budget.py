"""One persistent request budget per host, shared by all processes on the DB volume."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from requests.adapters import HTTPAdapter

from app.utils.process_lock import ProcessLock

# Request starts are spaced even for cold caches and parallel workers.
SPACING = {'api.jolpi.ca': .75, 'api.openf1.org': .3, 'press.pirelli.com': 1.5, 'content.presspage.com': 1.0}


class CoolingDown(httpx.HTTPError):
    def __init__(self, host: str, until: float):
        self.host = host
        self.until = datetime.fromtimestamp(until, timezone.utc)
        super().__init__(f'{host} waiting for Retry-After until {self.until.isoformat()}')


def retry_deadline(header: str | None, now: float) -> float:
    value = (header or '').strip()
    if value.isascii() and value.isdigit() and len(value) <= 9:
        return now + max(1, int(value))
    try:
        stamp = parsedate_to_datetime(value)
        return max(now + 1, stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).timestamp())
    except (ValueError, TypeError, OverflowError, OSError):
        return now + 3600


def _read(path: Path) -> tuple[float, float]:
    try:
        state = json.loads(path.read_text())
        return float(state['next']), float(state['retry'])
    except (FileNotFoundError, TypeError, KeyError, ValueError):
        return 0., 0.


def cooldowns(directory: Path) -> dict[str, str]:
    result = {}
    for host in SPACING:
        _, retry = _read(directory / f'.budget-{host}.json')
        if time.time() < retry:
            result[host] = datetime.fromtimestamp(retry, timezone.utc).isoformat()
    return result


def _update(host: str, *, retry: float | None = None) -> float:
    """Hold the OS lock only for atomic file updates, never during HTTP or pacing."""
    from app.db import db
    path = db.db_path.parent / f'.budget-{host}.json'
    lock = ProcessLock(path.with_suffix('.lock'))
    timeout = time.monotonic() + 2
    while not lock.acquire():
        if time.monotonic() >= timeout:
            raise TimeoutError(f'{host} request budget is busy')
        time.sleep(.01)
    try:
        now = time.time()
        earliest, paused = _read(path)
        if retry is not None:
            paused = max(paused, retry)
        elif paused > now:
            raise CoolingDown(host, paused)
        elif earliest > now:
            return earliest - now
        else:
            earliest = now + SPACING[host]
            paused = 0.
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps({'next': earliest, 'retry': paused}))
        temp.replace(path)
        return 0.
    finally:
        lock.close()


async def wait_turn(host: str) -> None:
    if host in SPACING:
        deadline = asyncio.get_running_loop().time() + 20
        while delay := await asyncio.to_thread(_update, host):
            if asyncio.get_running_loop().time() + delay > deadline:
                raise httpx.TimeoutException(f'{host} request budget exhausted')
            await asyncio.sleep(delay)


def wait_turn_sync(host: str) -> None:
    if host in SPACING:
        deadline = time.monotonic() + 20
        while delay := _update(host):
            if time.monotonic() + delay > deadline:
                raise TimeoutError(f'{host} request budget exhausted')
            time.sleep(delay)


def rate_limited_sync(host: str, header: str | None) -> float:
    fallback = '60' if host in ('api.openf1.org', 'api.jolpi.ca') else '3600'
    until = retry_deadline(header or fallback, time.time())
    if host in SPACING:
        _update(host, retry=until)
    return until


async def rate_limited(host: str, header: str | None) -> float:
    return await asyncio.to_thread(rate_limited_sync, host, header)


@asynccontextmanager
async def budgeted_get(session, url, **kwargs):
    host = urlsplit(url).hostname
    await wait_turn(host)
    async with session.get(url, **kwargs) as response:
        if response.status == 429:
            await rate_limited(host, response.headers.get('Retry-After'))
        yield response


async def httpx_get(client, url, **kwargs):
    host = urlsplit(url).hostname
    await wait_turn(host)
    response = await client.get(url, **kwargs)
    if getattr(response, 'status_code', None) == 429:
        await rate_limited(host, response.headers.get('Retry-After'))
    return response


class JolpicaAdapter(HTTPAdapter):
    """FastF1 uses requests-cache. Only pace real, uncached HTTP exchanges."""
    def send(self, request, **kwargs):
        host = 'api.jolpi.ca'
        wait_turn_sync(host)
        response = super().send(request, **kwargs)
        if response.status_code == 429:
            rate_limited_sync(host, response.headers.get('Retry-After'))
        return response


def pace_fastf1(cache) -> None:
    # FastF1 exposes no public adapter hook. Restrict changes to its own
    # sessions and Jolpica origin, leaving all other APIs and cache hits alone.
    for attr in ('_requests_session', '_requests_session_cached'):
        session = getattr(cache, attr, None)
        if session is not None:
            session.mount('https://api.jolpi.ca/', JolpicaAdapter())
