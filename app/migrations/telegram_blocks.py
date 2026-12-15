SCHEMA = """CREATE TABLE IF NOT EXISTS telegram_blocks (
    telegram_id INTEGER PRIMARY KEY CHECK (telegram_id > 0)
);"""


async def upgrade(conn):
    await conn.execute(SCHEMA)
