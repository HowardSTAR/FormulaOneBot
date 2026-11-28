async def upgrade(conn):
    async with conn.execute("PRAGMA table_info(users)") as cursor:
        columns = {row[1] for row in await cursor.fetchall()}
    if "language" not in columns:
        await conn.execute("ALTER TABLE users ADD COLUMN language TEXT CHECK (language IN ('ru', 'en'))")
