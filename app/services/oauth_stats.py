"""Anonymous optional button counts and confirmed account changes."""
import logging
import sqlite3
import time

from app.privacy import analytics_allowed
from app.services.social_login import ENDPOINTS, enabled


async def count(conn, provider, action):
    await conn.execute("""
        INSERT INTO oauth_counts VALUES(?,?,?,1)
        ON CONFLICT(at,provider,action) DO UPDATE SET n=n+1
    """, (int(time.time()), provider, action))


async def click(service, request, provider, source):
    if not analytics_allowed(request):
        return
    try:
        async with service.database.transaction() as conn:
            await count(conn, provider, source)
    except sqlite3.Error:
        logging.getLogger(__name__).warning("Could not count OAuth click")


async def connected(conn, uid, provider, source):
    await conn.execute("INSERT INTO oauth_connections(user_id,provider,source,at) VALUES(?,?,?,?)",
                       (uid, provider, source, time.time()))


async def report(conn, since, until):
    started = (await (await conn.execute("SELECT started FROM oauth_tracking")).fetchone())[0]
    items = {p: dict(provider=p, login=0, register=0, settings=0, account=0, returning=0,
                     registrations=0, linked_settings=0, linked_account=0) for p in ENDPOINTS}
    async with conn.execute("""SELECT provider, action, SUM(n) FROM oauth_counts
            WHERE at>=? AND at<? GROUP BY provider,action""", (since, until)) as rows:
        async for provider, action, n in rows:
            if provider in items:
                items[provider][action] = n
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
    return dict(started=started, linked=linked, settings=settings, items=visible)
