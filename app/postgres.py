"""PostgreSQL connection boundary for the application's asynchronous SQL API."""
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import psycopg
from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool


def dsn():
    secret = os.getenv('TT_POSTGRES_DSN_FILE')
    url = Path(secret).read_text().strip() if secret else os.getenv('TT_POSTGRES_URL', '')
    if (secret or os.getenv('TT_DATABASE') == 'postgres') and not url:
        raise RuntimeError('Missing PostgreSQL configuration')
    return url


def pool(url):
    return AsyncConnectionPool(
        url, min_size=0, max_size=12, open=False, timeout=15,
        kwargs=dict(autocommit=True, connect_timeout=5,
                    cursor_factory=psycopg.AsyncClientCursor),
        check=AsyncConnectionPool.check_connection,
    )


class Row(tuple):
    """Support both positional access and dict(row), like the old driver."""
    def __new__(cls, values, names):
        row = super().__new__(cls, values)
        row.names = names
        return row

    def keys(self):
        return self.names

    def __getitem__(self, key):
        return super().__getitem__(self.names.index(key) if isinstance(key, str) else key)


def _number(value):
    if isinstance(value, Decimal):
        return int(value) if value.as_tuple().exponent == 0 else float(value)
    return value


class Result:
    def __init__(self, rows=(), count=-1, last_id=None, description=None):
        self.description = description
        self.rows = iter(rows)
        self.rowcount = count
        self.lastrowid = last_id

    async def fetchone(self):
        return next(self.rows, None)

    async def fetchall(self):
        return list(self.rows)

    async def close(self):
        self.rows = iter(())

    async def __aiter__(self):
        for row in self.rows:
            yield row


class Query:
    def __init__(self, coro):
        self.coro = coro

    def __await__(self):
        return self.coro.__await__()

    async def __aenter__(self):
        self.cursor = await self.coro
        return self.cursor

    async def __aexit__(self, *exc):
        await self.cursor.close()


# Static SQL only. Never interpolate caller values into these translations.
_LAST_ID = re.compile(
    r'^INSERT INTO (users|prediction_leagues|web_notifications|race_game_scores|'
    r'admin_feedback_messages|tickets|ticket_posts|ticket_search|tt_items)\b', re.I)
_PARAMS = re.compile(r"""'(?:''|[^'])*'|"(?:""|[^"])*"|\?(\d*)""")
_IGNORE = re.compile(r'\bINSERT OR IGNORE INTO\b', re.I)


@lru_cache(maxsize=2048)
def statement(sql):
    sql = sql.strip().rstrip(';')
    if sql.upper().startswith('PRAGMA '):
        if re.fullmatch(r'PRAGMA (foreign_keys|busy_timeout)\s*=\s*(ON|\d+)', sql, re.I):
            return '', (), False
        raise ValueError('SQLite-only PRAGMA')
    if 'sqlite_master' in sql:
        sql = sql.replace('sqlite_master', """(SELECT table_name AS name,
            CASE table_type WHEN 'VIEW' THEN 'view' ELSE 'table' END AS type
            FROM information_schema.tables WHERE table_schema=current_schema()) AS objects""")
    if _IGNORE.search(sql):
        sql = _IGNORE.sub('INSERT INTO', sql)
        sql = re.sub(r'\s+RETURNING\b|$', lambda m: ' ON CONFLICT DO NOTHING' + m[0],
                     sql, count=1, flags=re.I)
    sql = re.sub(r'\bCURRENT_TIMESTAMP\b', 'utc_stamp()', sql, flags=re.I)
    sql = re.sub(r'(\b[\w.]+) COLLATE NOCASE', r'lower(\1)', sql, flags=re.I)
    sql = re.sub(r'\bdate\(([\w.]+)\)', r'substr(datetime(\1),1,10)', sql)
    sql = sql.replace("strftime('%Y', created_at)", 'substr(created_at,1,4)')
    sql = sql.replace("strftime('%s','now')", 'unixepoch()')
    sql = sql.replace("GLOB 'season-review:*'", "LIKE 'season-review:%'")
    sql = sql.replace('length(CAST(payload AS BLOB))', 'octet_length(payload)')
    sql = sql.replace('MIN(user_trophies.earned_at,excluded.earned_at)',
                      'LEAST(user_trophies.earned_at,excluded.earned_at)')
    sql = sql.replace("json_extract(p.payload,'$.actions[0].kwargs._forecast_deadline')",
                      "(p.payload::jsonb #>> '{actions,0,kwargs,_forecast_deadline}')")
    sql = sql.replace('json_each(?) j', 'jsonb_array_elements_text(?::jsonb) j')
    sql = sql.replace('f.user_id=j.value', 'f.user_id=j.value::bigint')
    sql = sql.replace('json_each(?)', 'jsonb_array_elements(?::jsonb)')
    sql = re.sub(r'\b((?:vc\.)?email)\s*=\s*\?', r'lower(\1)=lower(?)', sql,
                 flags=re.I) if not sql.upper().startswith('UPDATE USERS SET') else sql
    auto_id = bool(_LAST_ID.match(sql) and not re.search(r'\bRETURNING\b', sql, re.I))
    if auto_id:
        sql += ' RETURNING id'
    indexes = []

    def placeholder(match):
        if match[1] is None:
            return match[0]
        indexes.append(int(match[1]) - 1 if match[1] else len(indexes))
        return '%s'

    return _PARAMS.sub(placeholder, sql.replace('%', '%%')), tuple(indexes), auto_id


class Connection:
    postgres = True

    def __init__(self, raw=None, shared=None):
        self.raw = raw
        self.shared = shared

    @property
    def in_transaction(self):
        return self.raw is not None and self.raw.info.transaction_status != TransactionStatus.IDLE

    async def commit(self):
        if self.raw:
            await self.raw.commit()

    async def rollback(self):
        if self.raw:
            await self.raw.rollback()

    def execute(self, sql, parameters=()):
        return Query(self._execute(sql, parameters))

    async def execute_fetchall(self, sql, parameters=()):
        return await (await self.execute(sql, parameters)).fetchall()

    async def executemany(self, sql, parameters):
        return await self._execute(sql, parameters, many=True)

    async def _execute(self, sql, args, many=False):
        if self.shared:
            if sql.strip().upper().startswith('BEGIN'):
                raise RuntimeError('Use db.session() or db.transaction() for explicit transactions')
            async with self.shared.connection() as raw:
                return await Connection(raw)._execute(sql, args, many)
        try:
            if sql.strip().rstrip(';').upper() == 'BEGIN IMMEDIATE':
                # Multi-step operations (account merge, awards, settlement) previously
                # depended on a mutually exclusive read/modify/write phase.
                await self.raw.execute('BEGIN')
                await self.raw.execute('SELECT pg_advisory_xact_lock(724126481)')
                return Result()
            query, indexes, auto_id = statement(sql)
            if not query:
                return Result()
            if not self.in_transaction and re.match(r'^(INSERT|DELETE|UPDATE)\b', query, re.I):
                await self.raw.execute('BEGIN')

            def bind(row):
                return tuple(int(row[i]) if isinstance(row[i], bool) else row[i] for i in indexes)

            async with self.raw.cursor() as cur:
                if many:
                    # AsyncClientCursor does not support pipeline executemany.
                    count = 0
                    for row in args:
                        await cur.execute(query, bind(row))
                        count += cur.rowcount
                    return Result(count=count)
                await cur.execute(query, bind(args))
                if not cur.description:
                    return Result(count=cur.rowcount)
                names = tuple(c.name for c in cur.description)
                rows = [Row(tuple(map(_number, r)), names) for r in await cur.fetchall()]
                return Result(rows, cur.rowcount, rows[0][0] if rows and auto_id else None, cur.description)
        except psycopg.IntegrityError as exc:
            raise sqlite3.IntegrityError(exc.diag.constraint_name or exc.sqlstate) from None
        except psycopg.errors.LockNotAvailable:
            error = sqlite3.OperationalError('database is locked')
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error from None
        except psycopg.Error as exc:
            # Driver details may include personal data or a full rendered query.
            raise sqlite3.OperationalError(
                f'PostgreSQL {exc.sqlstate}: {exc.diag.message_primary or type(exc).__name__}'
            ) from None


@asynccontextmanager
async def session(connections, timeout=30, readonly=False):
    async with connections.connection() as raw:
        await raw.execute(f"SET lock_timeout = '{max(1, int(timeout * 1000))}ms'")
        if readonly:
            await raw.execute('BEGIN READ ONLY')
        conn = Connection(raw)
        try:
            yield conn
        finally:
            await conn.rollback()


async def require_current(conn):
    from app.migrations import LATEST_VERSION
    row = await (await conn.execute("""
        SELECT max(version),to_regclass('delivery_payloads'),to_regclass('tt_ledger'),
               to_regclass('admin_error_incidents') FROM schema_migrations
    """)).fetchone()
    if row[0] != LATEST_VERSION or not all(row[1:]):
        raise RuntimeError('PostgreSQL schema migration required')
