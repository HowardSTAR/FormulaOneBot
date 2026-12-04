"""Publication permissions are explicit; existing shares do not grant profile access."""


async def upgrade(conn):
    await conn.execute('''CREATE TABLE IF NOT EXISTS engagement_share_consents (
        token TEXT PRIMARY KEY REFERENCES engagement_shares(token) ON DELETE CASCADE,
        version TEXT NOT NULL, accepted REAL NOT NULL
    )''')
