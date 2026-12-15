"""Persistent per-recipient Telegram delivery; ambiguous sends are not replayed."""
import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager

import aiosqlite
from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError, TelegramBadRequest, TelegramNetworkError, TelegramServerError
from aiogram.types import InlineKeyboardMarkup

from app.config import season_review_chat_id
from app.db import db
from app.migrations.telegram_blocks import SCHEMA as blocks_schema
from app.utils.safe_send import _apply_sound_preference
from app.services.notification_clicks import SCHEMA as notification_clicks_schema, tracked_keyboard

logger = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS telegram_delivery_batches (
 event_key TEXT PRIMARY KEY, text TEXT NOT NULL, keyboard TEXT, expires REAL NOT NULL,
 created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_deliveries (
 event_key TEXT NOT NULL REFERENCES telegram_delivery_batches(event_key),
 telegram_id INTEGER NOT NULL, timezone TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt REAL NOT NULL DEFAULT 0, updated REAL NOT NULL,
 message_id INTEGER, error TEXT,
 PRIMARY KEY(event_key, telegram_id)
);
CREATE INDEX IF NOT EXISTS idx_telegram_deliveries_due ON telegram_deliveries(status,next_attempt);
CREATE INDEX IF NOT EXISTS idx_telegram_deliveries_message ON telegram_deliveries(telegram_id,message_id);
CREATE TABLE IF NOT EXISTS delivery_payloads (
 event_key TEXT PRIMARY KEY REFERENCES telegram_delivery_batches(event_key),
 channel TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS delivery_progress (
 event_key TEXT NOT NULL, recipient INTEGER NOT NULL, step INTEGER NOT NULL,
 PRIMARY KEY(event_key,recipient)
);
"""
from app.services.schedule_changes import SCHEMA as session_schedule_schema

SCHEMA += blocks_schema + notification_clicks_schema + session_schedule_schema


@asynccontextmanager
async def connection():
    async with aiosqlite.connect(db.db_path, timeout=30) as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute('PRAGMA foreign_keys=ON')
        yield conn


async def _block_private(conn, telegram_id):
    await conn.execute('INSERT OR IGNORE INTO telegram_blocks VALUES(?)', (telegram_id,))
    # Cancel queued jobs immediately, even if access returns before the next drain.
    await conn.execute("""UPDATE telegram_deliveries SET status='cancelled',error='telegram_blocked',updated=?
        WHERE telegram_id=? AND status IN ('pending','retry')
        AND NOT EXISTS (SELECT 1 FROM delivery_payloads p
                        WHERE p.event_key=telegram_deliveries.event_key AND p.channel='webpush')""",
        (time.time(), telegram_id))


async def set_private_block(telegram_id, blocked):
    async with connection() as conn:
        if blocked:
            await _block_private(conn, telegram_id)
        else:
            await conn.execute('DELETE FROM telegram_blocks WHERE telegram_id=?', (telegram_id,))
        await conn.commit()


async def enqueue(event_key, text, keyboard, users, expires, *, payload=None, english=None,
                  channel='telegram', initial_status='pending', send_at=None):
    """Freeze payload and audience atomically; retries cannot add recipients."""
    now = time.time()
    async with connection() as conn:
        await conn.execute('BEGIN IMMEDIATE')
        cursor = await conn.execute(
            'INSERT OR IGNORE INTO telegram_delivery_batches VALUES(?,?,?,?,?)',
            (event_key, text, keyboard.model_dump_json(exclude_none=True) if keyboard else None, expires, now))
        if cursor.rowcount:
            tracked = await tracked_keyboard(conn, event_key, keyboard)
            if tracked:
                await conn.execute('UPDATE telegram_delivery_batches SET keyboard=? WHERE event_key=?',
                                   (tracked.model_dump_json(exclude_none=True), event_key))
            if english is not None:
                await store_english_text(conn, event_key, *english)
            elif payload is not None:
                await conn.execute('INSERT INTO delivery_payloads VALUES(?,?,?)', (event_key,channel,json.dumps(payload)))
            await conn.executemany(
                """INSERT OR IGNORE INTO telegram_deliveries
                   (event_key,telegram_id,timezone,updated,status,next_attempt)
                   SELECT ?1,?2,?3,?4,?5,?6 WHERE ?7='webpush'
                   OR NOT EXISTS (SELECT 1 FROM telegram_blocks WHERE telegram_id=?2)""",
                [(event_key, int(user[0]), user[1] or 'Europe/Moscow', now, initial_status,
                  send_at[int(user[0])] if send_at is not None else 0, channel) for user in users])
        await conn.commit()


async def store_english_text(conn, event_key, text, keyboard):
    """Attach an English version to an existing text batch in its transaction."""
    tracked = await tracked_keyboard(conn, event_key, keyboard)
    base = await (await conn.execute(
        'SELECT text,keyboard FROM telegram_delivery_batches WHERE event_key=?', (event_key,),
    )).fetchone()
    # Older dispatchers still understand a conventional Russian send action.
    fallback = {'text': base['text'], 'parse_mode': 'HTML'}
    if base['keyboard']:
        fallback['reply_markup'] = json.loads(base['keyboard'])
    payload = {
        'actions': [{'method': 'send_message', 'kwargs': fallback}],
        'english_text': text,
        'english_keyboard': tracked.model_dump_json(exclude_none=True) if tracked else None,
    }
    await conn.execute('INSERT INTO delivery_payloads VALUES(?,?,?)',
                       (event_key, 'telegram', json.dumps(payload)))


async def delivery_counts(event_key):
    async with connection() as conn:
        rows = await (await conn.execute(
            'SELECT status,COUNT(*) n FROM telegram_deliveries WHERE event_key=? GROUP BY status', (event_key,))).fetchall()
        return {row['status']: row['n'] for row in rows}


async def prune_payloads():
    """Drop old binary bodies while retaining event keys, recipients and statuses."""
    async with connection() as conn:
        await conn.execute('BEGIN IMMEDIATE')
        eligible = "SELECT event_key FROM telegram_delivery_batches b WHERE expires<? AND NOT EXISTS (SELECT 1 FROM telegram_deliveries d WHERE d.event_key=b.event_key AND d.status IN ('pending','retry','sending'))"
        cutoff = time.time()-30*86400
        await conn.execute(f"UPDATE delivery_payloads SET payload='{{}}' WHERE event_key IN ({eligible})", (cutoff,))
        await conn.execute(f'DELETE FROM delivery_progress WHERE event_key IN ({eligible})', (cutoff,))
        await conn.execute(f"UPDATE telegram_delivery_batches SET text='',keyboard=NULL WHERE event_key IN ({eligible})", (cutoff,))
        await conn.commit()


async def drain(bot=None, *, event_key=None, event_prefix=None, limit=50):
    async with connection() as conn:
        for index in range(limit):
            now = time.time()
            await conn.execute('BEGIN IMMEDIATE')
            if index == 0:
                # A process might have died after Telegram accepted a message.
                await conn.execute("UPDATE telegram_deliveries SET status='unknown',error='worker_interrupted' WHERE status='sending' AND updated<?", (now-600,))
                await conn.execute("UPDATE telegram_deliveries SET status='expired',updated=? WHERE status IN ('pending','retry') AND event_key IN (SELECT event_key FROM telegram_delivery_batches WHERE expires<=?)", (now, now))
                await conn.execute(
                    """UPDATE telegram_deliveries AS d SET status='cancelled',updated=?
                       WHERE d.status IN ('pending','retry')
                         AND d.event_key NOT IN (SELECT event_key FROM delivery_payloads WHERE channel='webpush')
                         AND ((d.event_key GLOB 'season-review:*' AND d.telegram_id IS NOT ?)
                              OR (d.telegram_id>0 AND NOT EXISTS (
                                  SELECT 1 FROM users u WHERE u.telegram_id=d.telegram_id AND u.archived_at IS NULL))
                              OR (d.telegram_id<0 AND d.event_key NOT GLOB 'season-review:*'
                                  AND NOT EXISTS (SELECT 1 FROM group_chats g WHERE g.chat_id=d.telegram_id)))""",
                    (now, season_review_chat_id()),
                )
            cooldown = await (await conn.execute("SELECT MAX(next_attempt) FROM telegram_deliveries WHERE error='rate_limited'")).fetchone()
            telegram_ready = not cooldown[0] or cooldown[0] <= now
            row = await (await conn.execute(
                "SELECT d.*,b.text,b.keyboard,b.expires,p.channel,p.payload, EXISTS(SELECT 1 FROM telegram_blocks t WHERE t.telegram_id=d.telegram_id) AS blocked, "
                "json_type(p.payload,'$.english_text')='text' AS has_english "
                "FROM telegram_deliveries d JOIN telegram_delivery_batches b USING(event_key) LEFT JOIN delivery_payloads p USING(event_key) "
                "WHERE d.status IN ('pending','retry') AND d.next_attempt<=? AND b.expires>? AND (? IS NULL OR d.event_key=?) "
                "AND (? IS NULL OR substr(d.event_key,1,length(?))=?) "
                "AND (p.channel='webpush' OR ?) ORDER BY d.next_attempt,d.updated LIMIT 1",
                (now,now,event_key,event_key,event_prefix,event_prefix,event_prefix,
                 bool(bot is not None and telegram_ready)))).fetchone()
            # Also cover jobs queued before a block and producers that insert directly.
            if row and row['channel'] != 'webpush' and row['blocked']:
                await _block_private(conn, row['telegram_id'])
                await conn.commit()
                continue
            language = None
            allowed = True
            guard = None
            if row and row['channel'] != 'webpush' and row['telegram_id'] > 0:
                from app.services.companion import delivery_allowed
                preference = await (await conn.execute(
                    'SELECT id,language,notification_channel,notification_topics,reminder_sessions,notify_before,notify_before_mask FROM users '
                    'WHERE telegram_id=? AND archived_at IS NULL', (row['telegram_id'],),
                )).fetchone()
                allowed = preference is not None
                if preference:
                    language = preference['language']
                    allowed = await delivery_allowed(conn, preference, row['event_key'], 'telegram')
                    if allowed and row['event_key'].startswith('prediction:closing:'):
                        from app.services.session_alerts import telegram_deadline_guard
                        guard = await telegram_deadline_guard(conn, row, preference, now)
            if row and row['channel'] != 'webpush' and row['telegram_id'] < 0:
                if row['event_key'].startswith('season-review:'):
                    allowed = row['telegram_id'] == season_review_chat_id()
                else:
                    allowed = bool(await (await conn.execute(
                        "SELECT 1 FROM group_chats WHERE chat_id=?", (row['telegram_id'],)
                    )).fetchone())
            stale = False
            if row and row['channel'] != 'webpush':
                from app.services.schedule_changes import current_delivery
                stale = not await current_delivery(conn, row['event_key'], row['expires'])
            if row:
                await conn.execute("UPDATE telegram_deliveries SET status='sending',attempts=attempts+1,updated=? WHERE event_key=? AND telegram_id=?", (now,row['event_key'],row['telegram_id']))
            await conn.commit()
            if not row:
                return
            status, error, message_id, retry_at = 'sent', None, None, 0
            try:
                if stale:
                    status, error = 'cancelled', 'schedule_changed'
                elif not allowed:
                    status, error = 'cancelled', 'preference_changed'
                elif guard:
                    status, error, message_id, retry_at = guard
                elif row['has_english']:
                    variant = json.loads(row['payload'])
                    text_row = dict(row)
                    if language == 'en':
                        text_row.update(text=variant['english_text'], keyboard=variant['english_keyboard'])
                    status, error, message_id, retry_at = await _legacy_text(bot, text_row)
                elif row['payload']:
                    from app.services.delivery_adapters import dispatch
                    status, error, message_id, retry_at = await dispatch(bot, dict(row))
                else:
                    status, error, message_id, retry_at = await _legacy_text(bot, row)
            except TelegramRetryAfter as exc:
                status = 'retry' if row['attempts'] < 7 else 'failed'
                retry_at = time.time() + max(float(exc.retry_after), min(30 * 2**row['attempts'], 3600))
                error = 'rate_limited'
            except TelegramForbiddenError as exc:
                from app.services.error_alerts import redact
                detail = redact(' '.join(str(exc.message or '').split()))[:300]
                status, error = 'blocked', f'telegram_forbidden: {detail}' if detail else 'telegram_forbidden'
                if row['telegram_id'] > 0 and row['channel'] != 'webpush':
                    await _block_private(conn, row['telegram_id'])
            except TelegramBadRequest as exc:
                # A bare error code makes a rejected photo impossible to diagnose
                # after the request has finished. Telegram's description is the
                # only source of the specific 400 reason (caption, image, etc.).
                from app.services.error_alerts import redact
                detail = redact(' '.join(str(getattr(exc, 'message', '') or '').split()))[:300]
                status, error = 'failed', f'telegram_bad_request: {detail}' if detail else 'telegram_bad_request'
                logger.warning('Telegram rejected delivery event=%s recipient=%s: %s',
                               row['event_key'], row['telegram_id'], detail or 'Bad Request')
            except (TelegramNetworkError, TelegramServerError, TimeoutError):
                status, error = 'unknown', 'delivery_not_confirmed'
            except Exception:
                logger.exception('Outbox delivery failed for %s', row['event_key'])
                status, error = 'unknown', 'unexpected_delivery_error'
            await conn.execute(
                'UPDATE telegram_deliveries SET status=?,error=?,message_id=?,next_attempt=?,updated=? WHERE event_key=? AND telegram_id=?',
                (status,error,message_id,retry_at,time.time(),row['event_key'],row['telegram_id']))
            await conn.commit()
            logger.info('Delivery event=%s recipient=%s status=%s', row['event_key'],row['telegram_id'],status)
            await asyncio.sleep(0.05)


async def _legacy_text(bot, row):
    if row['event_key'].startswith('weekly-overtake:'):
        from app.services.weekly_race_overtakes import active_event
        async with connection() as conn:
            event = await active_event(conn,int(row['event_key'].split(':')[1]))
        if not event or event['recipient'] != row['telegram_id']:
            return 'cancelled', 'weekly_record_reclaimed', None, 0
    from app.utils.notifications import is_quiet_hours
    kwargs = dict(parse_mode='HTML', disable_notification=is_quiet_hours(row['timezone']))
    await _apply_sound_preference(row['telegram_id'], kwargs)
    if row['keyboard']:
        kwargs['reply_markup'] = InlineKeyboardMarkup.model_validate(json.loads(row['keyboard']))
    result = await bot.send_message(chat_id=row['telegram_id'], text=row['text'], **kwargs)
    return 'sent', None, result.message_id if isinstance(result.message_id, int) else None, 0
