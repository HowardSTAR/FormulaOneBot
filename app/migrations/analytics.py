"""Keep older views explicitly unclassified instead of guessing device types."""


async def upgrade(conn):
    await conn.execute("ALTER TABLE ui_events ADD COLUMN device_type TEXT NOT NULL DEFAULT 'unknown'")
