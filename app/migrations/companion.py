async def upgrade(conn):
    await conn.execute("ALTER TABLE users ADD COLUMN notification_topics INTEGER NOT NULL DEFAULT 31 CHECK (notification_topics BETWEEN 0 AND 31)")
    await conn.execute("ALTER TABLE users ADD COLUMN notification_channel TEXT CHECK (notification_channel IN ('telegram', 'web', 'inbox'))")
    await conn.execute("ALTER TABLE users ADD COLUMN companion_interest TEXT CHECK (companion_interest IN ('weekend', 'predictions', 'guide', 'skipped'))")
