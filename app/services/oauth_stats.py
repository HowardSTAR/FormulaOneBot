"""Aggregate authentication request metrics and confirmed account changes."""
import logging
import sqlite3
import time

from app.services.social_login import ENDPOINTS, enabled


BUCKET_SECONDS = 300


async def count(conn, provider, action):
    # No account, browser, IP, cookie, OAuth subject or exact event timestamp.
    bucket = int(time.time()) // BUCKET_SECONDS
    await conn.execute("""
        INSERT INTO oauth_request_totals VALUES(?,?,?,1)
        ON CONFLICT(bucket,provider,action) DO UPDATE SET n=oauth_request_totals.n+1
    """, (bucket, provider, action))
    await conn.execute("DELETE FROM oauth_request_totals WHERE bucket < ?",
                       (bucket - 366 * 86400 // BUCKET_SECONDS,))


async def click(service, provider, source):
    try:
        async with service.database.transaction() as conn:
            await count(conn, provider, source)
    except sqlite3.Error:
        logging.getLogger(__name__).warning("Could not count OAuth click")


async def connected(conn, uid, provider, source):
    await conn.execute("INSERT INTO oauth_connections(user_id,provider,source,at) VALUES(?,?,?,?)",
                       (uid, provider, source, time.time()))


async def report(conn, since, until):
    started, complete_since = await (await conn.execute("SELECT t.started, r.started FROM oauth_tracking t CROSS JOIN oauth_request_tracking r")).fetchone()
    items = {p: dict(provider=p, login=0, register=0, settings=0, account=0, returning=0,
                     registrations=0, linked_settings=0, linked_account=0) for p in ENDPOINTS}
    async with conn.execute("""SELECT provider, action, SUM(n) FROM oauth_counts
            WHERE at>=? AND at<? GROUP BY provider,action""", (since, until)) as rows:
        async for provider, action, n in rows:
            if provider in items:
                items[provider][action] = n
    # Historical rows remain opt-in. The new totals are additive, without backfilling.
    async with conn.execute("""SELECT provider, action, SUM(n) FROM oauth_request_totals
            WHERE bucket>=? AND bucket<=? GROUP BY provider,action""",
            (int(since) // BUCKET_SECONDS, int(until) // BUCKET_SECONDS)) as rows:
        async for provider, action, n in rows:
            if provider in items:
                items[provider][action] += n
    async with conn.execute("""SELECT provider, source, COUNT(DISTINCT user_id) FROM oauth_connections
            WHERE at>=? AND at<? GROUP BY provider,source""", (since, until)) as rows:
        async for provider, source, n in rows:
            if provider in items:
                items[provider]['registrations' if source == 'registration' else 'linked_' + source] = n
    linked, settings = await (await conn.execute("""
        SELECT COUNT(DISTINCT user_id), COUNT(DISTINCT CASE WHEN source='settings' THEN user_id END)
        FROM oauth_connections WHERE at>=? AND at<? AND source IN ('settings','account')
    """, (since, until))).fetchone()
    available = enabled(True)
    visible = [item for p, item in items.items() if p in available or any(v for k,v in item.items() if k != 'provider')]
    return dict(started=started, complete_since=complete_since, linked=linked, settings=settings, items=visible)
