"""Operational read model shared by worker probes and the existing admin UI."""
import asyncio
import json
import logging
import random
import shutil
import sqlite3
import time
from contextlib import asynccontextmanager, closing


from app.db import db

log = logging.getLogger(__name__)


@asynccontextmanager
async def connection(database=None, *, timeout=10):
    async with (database or db).session(timeout=timeout) as conn:
        yield conn


_RETRY_DELAYS = (.08, .2, .4, .8)
_BUSY_TIMEOUT = .5


async def _write_status(name, phase, sql, params, *, best_effort=False):
    """Only retry an idempotent metadata statement. Never replay a job."""
    started = time.monotonic()
    for attempt in range(len(_RETRY_DELAYS) + 1):
        try:
            async with connection(timeout=_BUSY_TIMEOUT) as conn:
                await conn.execute(sql, params)
                await conn.commit()
            return
        except sqlite3.OperationalError as exc:
            code = getattr(exc, 'sqlite_errorcode', 0) & 255
            busy = code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or str(exc) in (
                'database is locked', 'database table is locked', 'database is busy')
            waited = time.monotonic() - started
            if not busy or attempt == len(_RETRY_DELAYS):
                if not best_effort:
                    raise
                log.exception('Status write failed job=%s phase=%s waited=%.2fs', name, phase, waited)
                return
            delay = _RETRY_DELAYS[attempt] * random.uniform(.8, 1.2)
            log.warning('SQLite busy job=%s phase=%s waited=%.2fs retry_in=%.2fs', name, phase, waited, delay)
            await asyncio.sleep(delay)


async def component(name, instance, *, starting=False, stopping=False):
    now = time.time()
    if starting:
        await _write_status(name, 'starting',
            'INSERT INTO runtime_components VALUES(?,?,?,NULL,?) ON CONFLICT(name) DO UPDATE SET started=excluded.started,heartbeat=excluded.heartbeat,stopped=NULL,instance=excluded.instance',
            (name, now, now, instance))
    else:
        await _write_status(name, 'heartbeat',
            'UPDATE runtime_components SET heartbeat=?,stopped=? WHERE name=? AND instance=?',
            (now, now if stopping else None, name, instance))


async def heartbeat(name, instance):
    while True:
        try:
            await component(name, instance)
        except Exception:
            log.exception('Cannot persist %s heartbeat', name)
        await asyncio.sleep(15)


async def register_job(name, interval):
    await _write_status(name, 'register',
        'INSERT INTO runtime_jobs(name,interval_seconds) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET interval_seconds=excluded.interval_seconds',
        (name, interval))


async def run_tracked(name, function, *args, **kwargs):
    started = time.time()
    await _write_status(name, 'start', 'UPDATE runtime_jobs SET last_started=? WHERE name=?',
                        (started, name), best_effort=True)
    error = None
    try:
        return await function(*args, **kwargs)
    except asyncio.CancelledError:
        error = 'interrupted'
        raise
    except Exception as exc:
        error = type(exc).__name__
        raise
    finally:
        finished = time.time()
        await _write_status(name, 'finish', '''UPDATE runtime_jobs SET last_started=?,last_finished=?,duration=?,error=?,
            failures=CASE WHEN ? IS NULL THEN 0 ELSE failures+1 END,
            last_success=CASE WHEN ? IS NULL THEN ? ELSE last_success END
            WHERE name=? AND (last_finished IS NULL OR last_finished < ?)''',
            (started, finished, finished-started, error, error, error, finished, name, finished),
            best_effort=True)


def component_ready(path, name, max_age=90):
    try:
        if db.postgres:
            import psycopg
            from app.postgres import dsn
            try:
                with psycopg.connect(dsn(), connect_timeout=3) as conn:
                    row = conn.execute('SELECT heartbeat,stopped FROM runtime_components WHERE name=%s', (name,)).fetchone()
                return bool(row and row[1] is None and 0 <= time.time()-row[0] <= max_age)
            except psycopg.Error:
                return False
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)) as conn:
            row = conn.execute('SELECT heartbeat,stopped FROM runtime_components WHERE name=?',(name,)).fetchone()
        return bool(row and row[1] is None and 0 <= time.time()-row[0] <= max_age)
    except sqlite3.Error:
        return False


def worker_ready(path, max_age=90):
    return component_ready(path, 'worker', max_age)


async def _delivery_summary(conn, now):
    """All active deliveries, plus terminal outcomes updated within the past week."""
    rows = await (await conn.execute("""
        SELECT COALESCE(p.channel,'telegram') AS channel,
            CASE WHEN d.status IN ('pending','retry','sending') THEN 'queued'
                 WHEN d.status='cancelled' AND d.error='preference_changed' THEN 'cancelled_preferences'
                 WHEN d.status='cancelled' THEN 'cancelled_other'
                 ELSE d.status END AS outcome, COUNT(*) AS recipients
        FROM telegram_deliveries d LEFT JOIN delivery_payloads p USING(event_key)
        WHERE d.updated>=? OR d.status IN ('pending','retry','sending')
        GROUP BY 1,2""", (now-7*86400,))).fetchall()
    outcomes = ('queued', 'sent', 'cancelled_preferences', 'cancelled_other', 'failed', 'unknown', 'blocked', 'expired')
    result = {channel: dict.fromkeys(outcomes, 0) for channel in ('telegram', 'webpush')}
    for channel, outcome, recipients in rows:
        if channel in result and outcome in outcomes:
            result[channel][outcome] = recipients
    return result


async def diagnostics(database=None):
    now = time.time()
    database = database or db
    async with connection(database) as conn:
        components = [dict(r) for r in await (await conn.execute('SELECT * FROM runtime_components ORDER BY name')).fetchall()]
        jobs = [dict(r) for r in await (await conn.execute('SELECT * FROM runtime_jobs ORDER BY name')).fetchall()]
        forecast = await (await conn.execute("SELECT COUNT(*) pending,MIN(created_at) oldest FROM prediction_analytics WHERE status='pending'")).fetchone()
        deliveries = await _delivery_summary(conn, now)
    for item in components:
        item['healthy'] = item['stopped'] is None and 0 <= now-item['heartbeat'] <= 90
        item.pop('instance')
    worker = next((r for r in components if r['name'] == 'worker'), None)
    for item in jobs:
        reference = item['last_success'] or (worker['started'] if worker else 0)
        item['overdue'] = now-reference > max(90, 3*item['interval_seconds'])
        item['success_age_seconds'] = max(0, int(now-item['last_success'])) if item['last_success'] else None
    from app.services.pirelli_motorsport import source_status
    from app.services.source_budget import cooldowns
    sources = {'pirelli': await asyncio.to_thread(source_status, database.db_path.parent),
               'cooldowns': await asyncio.to_thread(cooldowns, database.db_path.parent)}
    disk = await asyncio.to_thread(shutil.disk_usage, database.db_path.parent)
    level = 'critical' if disk.free <= 3 * 2**30 else 'warning' if disk.free <= 5 * 2**30 else 'ok'
    return {'worker_healthy': bool(worker and worker['healthy']), 'components': components,
            'jobs': jobs, 'forecasts': dict(forecast), 'sources': sources, 'deliveries': deliveries,
            'disk_level': level, 'disk_free_bytes': disk.free}


def _host_metrics(directory):
    try:
        path = directory / 'host-metrics.json'
        with path.open('rb') as handle:
            sample = json.loads(handle.read(65536))
        # Never pass Redis identifiers, logs, or unrecognised keys through the API.
        numeric = ('checked', 'available_mb', 'certificate_days', 'redis_errors')
        if not isinstance(sample.get('checked'), int) or not isinstance(sample.get('http'), dict):
            return None
        values = {k: sample.get(k) if type(sample.get(k)) is int else None for k in numeric}
        values['http'] = {k: sample['http'].get(k) if type(sample['http'].get(k)) is int else None
                          for k in ('requests', 'cancelled', 'server_errors', 'p95_ms', 'upstream_header_p95_ms')}
        return values
    except (OSError, ValueError, AttributeError):
        return None


async def status(database=None):
    from app.utils.backup import backup_status
    result = await diagnostics(database)
    result['backups'] = await asyncio.to_thread(backup_status)
    result['host'] = await asyncio.to_thread(_host_metrics, (database or db).db_path.parent)
    return result
