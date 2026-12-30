"""Ordered, restartable migrations; runtime processes can require a ready schema."""
import asyncio
import time

from app.utils.process_lock import ProcessLock

LATEST_VERSION = 12


async def migrate(database):
    lock = ProcessLock(database.db_path.with_suffix('.migrate.lock'))
    deadline = time.monotonic() + 60
    while not lock.acquire():
        if time.monotonic() >= deadline:
            raise RuntimeError('Database migration is already running')
        await asyncio.sleep(.1)
    try:
        conn = database.conn
        await conn.execute('CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at REAL NOT NULL)')
        await conn.commit()
        applied = {r[0] for r in await (await conn.execute('SELECT version FROM schema_migrations')).fetchall()}
        if applied - set(range(1, LATEST_VERSION + 1)):
            raise RuntimeError('Database schema is newer than this application')
        if 1 not in applied:
            from app.migrations.legacy import initialize_legacy_schema
            # The existing idempotent schema also upgrades pre-migration databases.
            # It contains executescript, so the OS lock covers its internal commits.
            await initialize_legacy_schema(conn)
            await conn.execute('INSERT INTO schema_migrations VALUES(1,?)', (time.time(),))
            await conn.commit()
        from app.migrations.runtime import upgrade as runtime_upgrade
        from app.migrations.championship import upgrade as championship_upgrade
        from app.migrations.home_favorites import upgrade as home_favorites_upgrade
        from app.migrations.language import upgrade as language_upgrade
        from app.migrations.race_recap import upgrade as race_recap_upgrade
        from app.migrations.companion import upgrade as companion_upgrade
        from app.migrations.privacy import upgrade as privacy_upgrade
        from app.migrations.fan import upgrade as fan_upgrade
        from app.migrations.support import upgrade as support_upgrade
        from app.migrations.coins import upgrade as coins_upgrade
        from app.migrations.shop import upgrade as shop_upgrade
        for version, upgrade in ((2, runtime_upgrade), (3, championship_upgrade), (4, home_favorites_upgrade),
                                 (5, language_upgrade), (6, race_recap_upgrade), (7, companion_upgrade),
                                 (8, privacy_upgrade), (9, fan_upgrade), (10, support_upgrade), (11, coins_upgrade), (12, shop_upgrade)):
            if version in applied:
                continue
            await conn.execute('BEGIN IMMEDIATE')
            try:
                await upgrade(conn)
                await conn.execute('INSERT INTO schema_migrations VALUES(?,?)', (version, time.time()))
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        from app.migrations.social_login import install as install_social_login, install_links
        await install_social_login(conn)
        from app.migrations.delivery_media import install as install_delivery_media
        from app.migrations.collections import install
        await conn.execute("BEGIN IMMEDIATE")
        try:
            await install_delivery_media(conn)
            await install_links(conn)
            await install(conn)
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
        # Keep the nine-column ui_events insert and schema version readable on rollback.
        await conn.execute("""CREATE TABLE IF NOT EXISTS ui_event_devices(
            event_id TEXT PRIMARY KEY REFERENCES ui_events(event_id) ON DELETE CASCADE,
            device_type TEXT NOT NULL
        )""")
        # Jenkins verifies that the preceding release can still open the migrated database.
        from app.migrations.telegram_blocks import SCHEMA as telegram_blocks_schema
        await conn.execute(telegram_blocks_schema)
        # Additive indexes are compatible with the previous schema reader.
        await conn.execute("""CREATE INDEX IF NOT EXISTS idx_telegram_cooldown
                              ON telegram_deliveries(next_attempt) WHERE error='rate_limited'""")
        await conn.execute("""CREATE INDEX IF NOT EXISTS idx_web_push_owner
                              ON web_push_subscriptions(user_id)""")
        await conn.execute("""CREATE TABLE IF NOT EXISTS game_attempts(
            telegram_id INTEGER PRIMARY KEY REFERENCES reaction_leaderboard_profiles(telegram_id) ON DELETE CASCADE,
            variant TEXT NOT NULL, token TEXT NOT NULL, started REAL NOT NULL
        )""")
        await conn.commit()
    finally:
        lock.close()


async def require_current(conn):
    if getattr(conn, "postgres", False):
        from app.postgres import require_current as check
        return await check(conn)
    try:
        version = (await (await conn.execute('SELECT MAX(version) FROM schema_migrations')).fetchone())[0]
    except Exception as exc:
        raise RuntimeError('Run python -m app.migrate before starting the application') from exc
    blocks_table = await (await conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='telegram_blocks'"
    )).fetchone()
    media_view = await (await conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='view' AND name='delivery_payloads'"
    )).fetchone()
    social_login = await (await conn.execute(
        "SELECT 1 FROM pragma_table_info('users') WHERE name='oauth_key' "
        "AND (SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
        "AND name IN ('oauth_identities','oauth_pairings','oauth_connections','oauth_counts','oauth_tracking','oauth_request_totals','oauth_request_tracking'))=7"
    )).fetchone()
    if version != LATEST_VERSION or blocks_table is None or social_login is None or media_view is None:
        raise RuntimeError('Database migration required: python -m app.migrate')
