"""Content-addressed Telegram media. Keep filenames, captions and recipients separate."""
import asyncio
import hashlib
import re

# Match only literal JSON fields. A quote inside a caption is escaped by json.dumps.
_INLINE = re.compile(r'"_file"\s*:\s*"([A-Za-z0-9+/]{4096,}={0,2})(?=")')


def split_files(payload: str) -> tuple[str, list]:
    parts = []
    offset = 0
    for match in _INLINE.finditer(payload):
        body = match[1]
        digest = hashlib.sha256(body.encode('ascii')).hexdigest()
        parts.append((payload[offset:match.start(1)], digest, body))
        offset = match.end(1)
    return payload[offset:], parts


async def store_parts(conn, key, parts):
    for ordinal, (prefix, digest, body) in enumerate(parts):
        await conn.execute('INSERT OR IGNORE INTO delivery_media VALUES(?,?)', (digest, body))
        await conn.execute('INSERT INTO delivery_media_parts VALUES(?,?,?,?)', (key, ordinal, prefix, digest))


async def compact_existing(conn, *, byte_budget=32*1024*1024):
    """Incrementally convert older inline payloads, with no change to dispatch state."""
    after = ''
    while byte_budget > 0:
        rows = await (await conn.execute("""
            SELECT event_key,payload FROM delivery_payload_tails t
            WHERE event_key>? AND channel='telegram'
            AND NOT EXISTS(SELECT 1 FROM delivery_media_parts p WHERE p.event_key=t.event_key)
            AND length(CAST(payload AS BLOB))>4096 AND instr(payload,'"_file"')>0
            ORDER BY event_key LIMIT 8""", (after,))).fetchall()
        if not rows:
            return
        for key, raw in rows:
            after = key
            tail, parts = await asyncio.to_thread(split_files, raw)
            if not parts:
                continue
            await conn.execute('BEGIN IMMEDIATE')
            # The dispatcher may have replaced the upload with Telegram file IDs.
            cursor = await conn.execute("""UPDATE delivery_payload_tails SET payload=?
                WHERE event_key=? AND payload=? AND NOT EXISTS
                (SELECT 1 FROM delivery_media_parts WHERE event_key=?)""", (tail, key, raw, key))
            if cursor.rowcount:
                await store_parts(conn, key, parts)
                byte_budget -= len(raw)
            await conn.commit()
            if byte_budget <= 0:
                return
            await asyncio.sleep(.02)
