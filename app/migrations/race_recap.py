async def upgrade(conn):
    async with conn.execute("PRAGMA table_info(users)") as cursor:
        columns = {row[1] for row in await cursor.fetchall()}
    if "race_recap_enabled" not in columns:
        await conn.execute(
            "ALTER TABLE users ADD COLUMN race_recap_enabled INTEGER NOT NULL DEFAULT 0 "
            "CHECK (race_recap_enabled IN (0, 1))"
        )
