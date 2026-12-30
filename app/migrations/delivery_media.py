"""Share identical inline files while preserving the previous worker's SQL API.

Existing rows remain in place. The compatibility view concatenates ordered JSON
fragments with their unmodified base64 content, followed by the final fragment.
Legacy writers can still insert a complete payload and update or discard it.
"""
PAYLOAD_SCHEMA = """
CREATE TABLE IF NOT EXISTS telegram_delivery_batches (
 event_key TEXT PRIMARY KEY, text TEXT NOT NULL, keyboard TEXT, expires REAL NOT NULL,
 created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS delivery_payloads (
 event_key TEXT PRIMARY KEY REFERENCES telegram_delivery_batches(event_key),
 channel TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS delivery_progress (
 event_key TEXT NOT NULL, recipient INTEGER NOT NULL, step INTEGER NOT NULL,
 PRIMARY KEY(event_key,recipient)
);
"""

DDL = (
    "ALTER TABLE delivery_payloads RENAME TO delivery_payload_tails",
    """CREATE TABLE delivery_media(
        digest TEXT PRIMARY KEY, body TEXT NOT NULL
    )""",
    """CREATE TABLE delivery_media_parts(
        event_key TEXT NOT NULL REFERENCES delivery_payload_tails(event_key) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL, prefix TEXT NOT NULL,
        digest TEXT NOT NULL REFERENCES delivery_media(digest),
        PRIMARY KEY(event_key,ordinal)
    )""",
    "CREATE INDEX idx_delivery_media_digest ON delivery_media_parts(digest)",
    """CREATE VIEW delivery_payloads AS SELECT t.event_key, t.channel,
        COALESCE((SELECT group_concat(piece, '') FROM (
            SELECT p.prefix || m.body AS piece FROM delivery_media_parts p
            JOIN delivery_media m ON m.digest=p.digest
            WHERE p.event_key=t.event_key ORDER BY p.ordinal
        )), '') || t.payload AS payload FROM delivery_payload_tails t""",
    """CREATE TRIGGER delivery_media_cleanup AFTER DELETE ON delivery_media_parts BEGIN
        DELETE FROM delivery_media WHERE digest=OLD.digest
        AND NOT EXISTS (SELECT 1 FROM delivery_media_parts WHERE digest=OLD.digest);
    END""",
    """CREATE TRIGGER delivery_payload_overwrite AFTER UPDATE OF payload ON delivery_payload_tails BEGIN
        DELETE FROM delivery_media_parts WHERE event_key=OLD.event_key;
    END""",
    """CREATE TRIGGER delivery_payload_insert INSTEAD OF INSERT ON delivery_payloads BEGIN
        INSERT INTO delivery_payload_tails VALUES(NEW.event_key,NEW.channel,NEW.payload);
    END""",
    """CREATE TRIGGER delivery_payload_update INSTEAD OF UPDATE ON delivery_payloads BEGIN
        UPDATE delivery_payload_tails SET channel=NEW.channel,payload=NEW.payload
        WHERE event_key=OLD.event_key;
    END""",
    """CREATE TRIGGER delivery_payload_delete INSTEAD OF DELETE ON delivery_payloads BEGIN
        DELETE FROM delivery_media_parts WHERE event_key=OLD.event_key;
        DELETE FROM delivery_payload_tails WHERE event_key=OLD.event_key;
    END""",
)


async def install(conn):
    # Some earlier databases predate payload storage. Bootstrap these tables
    # inside the existing migration transaction (executescript would commit).
    row = await (await conn.execute("SELECT type FROM sqlite_master WHERE name='delivery_payloads'")).fetchone()
    if not row:
        for statement in PAYLOAD_SCHEMA.strip().rstrip(';').split(';'):
            await conn.execute(statement)
    if not row or row[0] == 'table':
        for statement in DDL:
            await conn.execute(statement)
    await conn.execute('CREATE INDEX IF NOT EXISTS idx_delivery_expiry ON telegram_delivery_batches(expires,event_key)')
    if await (await conn.execute("SELECT 1 FROM pragma_table_info('telegram_deliveries') WHERE name='updated'")).fetchone():
        await conn.execute('CREATE INDEX IF NOT EXISTS idx_delivery_updated ON telegram_deliveries(updated)')
