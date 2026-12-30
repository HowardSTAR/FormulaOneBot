"""Read-only release checks, run inside the candidate container."""
import asyncio
import time
from datetime import datetime, timezone

from app.db import db
from app.services import game_seasons, operations, product_analytics, user_profiles
from app.api.miniapp_api import healthcheck
from app.services.prediction_service import get_prediction_leaderboard


async def check():
    if not db.postgres:
        raise RuntimeError('Expected PostgreSQL')
    try:
        await db.initialize()
        await healthcheck()
        await operations.diagnostics()
        await user_profiles.identities()
        await get_prediction_leaderboard(datetime.now(timezone.utc).year)
        await game_seasons.standings(db.conn, datetime.now(timezone.utc).year)
        await product_analytics.report(db.conn, time.time() - 86400 * 30)
        async with db.session(readonly=True) as conn:
            await conn.execute_fetchall('SELECT event_key FROM delivery_payloads LIMIT 3')
            await conn.execute_fetchall('SELECT id FROM users WHERE archived_at IS NULL LIMIT 1')
        print('PostgreSQL application checks passed')
    finally:
        await db.close()


asyncio.run(check())
