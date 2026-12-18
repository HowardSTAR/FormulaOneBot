"""Allow a provider identity instead of an email, preserving existing user IDs."""
import re


async def install(conn):
    columns = await (await conn.execute('PRAGMA table_info(users)')).fetchall()
    if any(row[1] == 'oauth_key' for row in columns):
        return
    await conn.commit()
    await conn.execute('PRAGMA foreign_keys=OFF')
    try:
        await conn.execute('BEGIN IMMEDIATE')
        ddl = (await (await conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='users' AND type='table'"
        )).fetchone())[0]
        # Preserve columns added by later releases and custom indexes.
        ddl = 'CREATE TABLE users_social ' + ddl[ddl.index('('):]
        ddl, count = re.subn(
            r'CHECK\s*\(email IS NOT NULL OR telegram_id IS NOT NULL\)',
            'oauth_key TEXT UNIQUE, CHECK (email IS NOT NULL OR telegram_id IS NOT NULL OR oauth_key IS NOT NULL)',
            ddl, flags=re.I)
        if count == 0 and not re.search(r'CHECK\s*\([^)]*(?:email|telegram_id)', ddl, re.I):
            # Early database versions have no identity constraint to relax.
            # ALTER preserves their rows, indexes and all referencing tables.
            await conn.execute('ALTER TABLE users ADD COLUMN oauth_key TEXT')
            await conn.execute('CREATE UNIQUE INDEX users_oauth_key ON users(oauth_key)')
            await conn.commit()
            return
        if count != 1:
            raise RuntimeError('Unexpected users identity constraint')
        extras = await (await conn.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name='users' AND type IN ('index','trigger') AND sql IS NOT NULL"
        )).fetchall()
        seq = await (await conn.execute("SELECT seq FROM sqlite_sequence WHERE name='users'")).fetchone()
        await conn.execute(ddl)
        names = ','.join('"' + row[1].replace('"', '""') + '"' for row in columns)
        await conn.execute(f'INSERT INTO users_social ({names}) SELECT {names} FROM users')
        await conn.execute('DROP TABLE users')
        await conn.execute('ALTER TABLE users_social RENAME TO users')
        if seq:
            await conn.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name='users'", (seq[0],))
        for row in extras:
            await conn.execute(row[0])
        if await (await conn.execute('PRAGMA foreign_key_check')).fetchone():
            raise RuntimeError('Foreign key check failed after users migration')
        await conn.commit()
    except BaseException:
        await conn.rollback()
        raise
    finally:
        await conn.execute('PRAGMA foreign_keys=ON')


async def install_links(conn):
    # users.oauth_key remains the original identity for social-only accounts.
    await conn.execute("""CREATE TABLE IF NOT EXISTS oauth_identities(
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        provider TEXT NOT NULL, oauth_key TEXT NOT NULL UNIQUE,
        PRIMARY KEY(user_id, provider)
    )""")
    await conn.execute("""CREATE TABLE IF NOT EXISTS oauth_pairings(
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        provider TEXT NOT NULL, ticket_hash TEXT NOT NULL UNIQUE,
        expires INTEGER NOT NULL, oauth_key TEXT, code_hash TEXT
    )""")
    columns = await (await conn.execute('PRAGMA table_info(oauth_pairings)')).fetchall()
    if not any(row[1] == 'source' for row in columns):
        await conn.execute("ALTER TABLE oauth_pairings ADD COLUMN source TEXT NOT NULL DEFAULT 'account'")
    await conn.execute("""CREATE TABLE IF NOT EXISTS oauth_counts(
        at INTEGER NOT NULL, provider TEXT NOT NULL, action TEXT NOT NULL, n INTEGER NOT NULL,
        PRIMARY KEY(at, provider, action)
    ) WITHOUT ROWID""")
    await conn.execute("""CREATE TABLE IF NOT EXISTS oauth_connections(
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        provider TEXT NOT NULL, source TEXT NOT NULL, at REAL NOT NULL,
        PRIMARY KEY(user_id, provider)
    )""")
    await conn.execute("CREATE INDEX IF NOT EXISTS oauth_connections_at ON oauth_connections(at)")
    await conn.execute("""CREATE TABLE IF NOT EXISTS oauth_tracking(
        id INTEGER PRIMARY KEY CHECK(id=1), started INTEGER NOT NULL
    )""")
    await conn.execute("INSERT OR IGNORE INTO oauth_tracking(id, started) VALUES(1, strftime('%s','now'))")
    # Operational totals are separate from the historical opt-in click counts.
    await conn.execute("""CREATE TABLE IF NOT EXISTS oauth_request_totals(
        bucket INTEGER NOT NULL, provider TEXT NOT NULL, action TEXT NOT NULL, n INTEGER NOT NULL,
        PRIMARY KEY(bucket, provider, action)
    ) WITHOUT ROWID""")
    await conn.execute("""CREATE TABLE IF NOT EXISTS oauth_request_tracking(
        id INTEGER PRIMARY KEY CHECK(id=1), started INTEGER NOT NULL
    )""")
    await conn.execute("INSERT OR IGNORE INTO oauth_request_tracking VALUES(1, strftime('%s','now'))")
