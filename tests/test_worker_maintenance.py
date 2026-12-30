"""Offline concurrency, storage compatibility and source failure drills."""
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import httpx
import pytest

from app.services import operations, pirelli_motorsport as pirelli, source_budget, telegram_outbox as queue
from app.services.delivery_adapters import encode, queued_photo
from app.worker import START_OFFSETS

pytestmark = pytest.mark.asyncio


async def scalar(conn, query, params=()):
    return (await (await conn.execute(query, params)).fetchone())[0]


@pytest.mark.sqlite
async def test_busy_status_does_not_skip_or_replay_jobs(db_session, monkeypatch, caplog):
    assert len({START_OFFSETS[key] for key in ('delivery_retention', 'backup', 'pirelli_motorsport')}) == 3
    await operations.register_job('delivery', 5)
    monkeypatch.setattr(operations, '_BUSY_TIMEOUT', .01)
    monkeypatch.setattr(operations, '_RETRY_DELAYS', (.01, .01, .1))
    async with aiosqlite.connect(db_session.db_path) as writer:
        await writer.execute('BEGIN IMMEDIATE')
        calls = []

        async def deliver():
            calls.append(1)
            await writer.rollback()
            return 'receipt'

        assert await operations.run_tracked('delivery', deliver) == 'receipt'
        assert calls == [1]
        assert 'job=delivery phase=start' in caplog.text
        assert await scalar(db_session.conn, 'SELECT last_success FROM runtime_jobs')

        async def failure():
            calls.append(2)
            await writer.execute('BEGIN IMMEDIATE')
            raise ValueError('application_error')

        task = asyncio.create_task(operations.run_tracked('delivery', failure))
        while not writer.in_transaction:
            await asyncio.sleep(.005)
        await asyncio.sleep(.04)
        await writer.rollback()
        with pytest.raises(ValueError, match='application_error'):
            await task
        assert 'job=delivery phase=finish' in caplog.text
        assert calls == [1, 2]
        status = await operations.diagnostics()
        assert status['jobs'][0]['failures'] == 1
        assert status['jobs'][0]['success_age_seconds'] >= 0
        assert status['sources']['pirelli']['state'] == 'empty'
        assert status['disk_level'] in {'ok', 'warning', 'critical'}


async def test_album_shared_once_and_legacy_sql_round_trip(db_session):
    conn = db_session.conn
    image, video = b'p' * 7000, b'q' * 7500
    payloads = {}
    for key in ('first', 'second'):
        # Captions containing the literal JSON field must survive untouched.
        value = {'caption': key + ' "_file": "' + 'x' * 5000 + '"', 'media': encode([image, video, image])}
        payloads[key] = value
        await queue.enqueue(key, '', None, [], time.time() + 100, payload=value)
    assert await scalar(conn, 'SELECT COUNT(*) FROM delivery_media') == 2
    assert await scalar(conn, 'SELECT COUNT(*) FROM delivery_media_parts') == 6
    await db_session.init_tables()  # Migration can be retried.
    for key, original in payloads.items():
        raw = await scalar(conn, 'SELECT payload FROM delivery_payloads WHERE event_key=?', (key,))
        assert json.loads(raw) == original
    await conn.execute("UPDATE delivery_payloads SET payload='{}' WHERE event_key='first'")
    assert await scalar(conn, 'SELECT COUNT(*) FROM delivery_media') == 2
    await conn.execute("DELETE FROM delivery_payloads WHERE event_key='second'")
    assert await scalar(conn, 'SELECT COUNT(*) FROM delivery_media') == 0
    check = "SELECT 1 FROM pg_constraint WHERE contype='f' AND NOT convalidated" if db_session.postgres else 'PRAGMA foreign_key_check'
    assert not await (await conn.execute(check)).fetchall()


async def test_legacy_backfill_and_seven_retention_cycles(db_session):
    conn = db_session.conn
    old = time.time() - 31 * 86400
    raw = json.dumps({'actions': [encode(b'image' * 1500)]})
    for i, status in enumerate(('pending', 'retry', 'sending', 'sent', 'expired', 'cancelled', 'unknown')):
        key = f'message-{i}'
        await queue.enqueue(key, 'text', None, [(123, 'UTC')], old, initial_status=status)
        # SQL used by the preceding app version during rollback.
        await conn.execute('INSERT INTO delivery_payloads VALUES(?,?,?)', (key, 'telegram', raw))
        await conn.execute('INSERT INTO delivery_progress VALUES(?,?,?)', (key, 123, 1))
        await conn.commit()
    await conn.execute('CREATE TABLE touched(n INTEGER)')
    if db_session.postgres:
        await conn.execute("""CREATE FUNCTION count_prune() RETURNS trigger LANGUAGE plpgsql AS $$
          BEGIN INSERT INTO touched VALUES(1); RETURN NEW; END $$""")
        await conn.execute("""CREATE TRIGGER count_prune AFTER UPDATE OF payload ON delivery_payload_tails
          FOR EACH ROW WHEN (NEW.payload='{}') EXECUTE FUNCTION count_prune()""")
    else:
        await conn.execute("""CREATE TRIGGER count_prune AFTER UPDATE OF payload ON delivery_payload_tails
        WHEN NEW.payload='{}' BEGIN INSERT INTO touched VALUES(1); END""")
    await conn.commit()
    for _ in range(7):
        await queue.prune_payloads(batch_size=2)
    assert await scalar(conn, 'SELECT COUNT(*) FROM touched') == 4
    assert await scalar(conn, 'SELECT COUNT(*) FROM delivery_progress') == 3
    assert await scalar(conn, 'SELECT COUNT(*) FROM delivery_media') == 1
    assert await scalar(conn, 'SELECT COUNT(*) FROM delivery_media_parts') == 3
    assert await scalar(conn, 'SELECT COUNT(*) FROM telegram_deliveries') == 7
    assert await scalar(conn, 'SELECT COUNT(*) FROM delivery_payloads WHERE payload=?', (raw,)) == 3
    assert await queue.delivery_counts('message-6') == {'unknown': 1}
    await conn.execute("UPDATE telegram_deliveries SET status='sent'")
    await conn.commit()
    await queue.prune_payloads()
    assert await scalar(conn, 'SELECT COUNT(*) FROM delivery_media') == 0


async def test_shared_photo_delivery_keeps_individual_captions(db_session):
    await db_session.conn.executemany('INSERT INTO group_chats(chat_id) VALUES(?)', [(-10,), (-20,)])
    await db_session.conn.commit()
    image = b'png' * 2200
    bot = SimpleNamespace(send_photo=AsyncMock(return_value=SimpleNamespace(message_id=7)))
    for recipient in (-10, -20):
        await queued_photo(bot, recipient, image, delivery_key='classification', caption=str(recipient))
    await asyncio.gather(queue.drain(bot), queue.drain(bot))
    assert await scalar(db_session.conn, 'SELECT COUNT(*) FROM delivery_media') == 1
    assert bot.send_photo.await_count == 2
    for call in bot.send_photo.await_args_list:
        assert call.kwargs['photo'].data == image
        assert call.kwargs['caption'] == str(call.kwargs['chat_id'])


async def test_host_budget_across_http_clients(db_session, monkeypatch):
    host = 'api.jolpi.ca'
    monkeypatch.setitem(source_budget.SPACING, host, .04)
    await source_budget.wait_turn(host)
    assert await asyncio.to_thread(source_budget._update, host) > 0
    url = f'https://{host}/ergast/f1/'
    future = datetime.now(timezone.utc) + timedelta(hours=5)
    client = AsyncMock()
    client.get.return_value = httpx.Response(429, headers={'Retry-After': format_datetime(future)})
    await source_budget.httpx_get(client, url)
    with pytest.raises(source_budget.CoolingDown):
        async with source_budget.budgeted_get(None, url):
            pytest.fail('must not send a request')
    await source_budget.wait_turn('press.pirelli.com')
    paused = source_budget.cooldowns(db_session.db_path.parent)
    assert datetime.fromisoformat(paused[host]) == future.replace(microsecond=0)
    assert source_budget.retry_deadline('invalid', 1000) == 4600
    assert source_budget.retry_deadline('7200', 1000) == 8200


def schedule(monkeypatch):
    from app import f1_data
    monkeypatch.setattr(f1_data, 'get_season_schedule_short_async', AsyncMock(return_value=[
        {'event_name': 'Test Grand Prix', 'location': 'Test City', 'round': 1, 'date': '2026-03-10'},
    ]))


async def test_index_limit_keeps_history_and_reports_incomplete_stage(monkeypatch, db_session):
    schedule(monkeypatch)
    request = httpx.Request('GET', 'https://press.pirelli.com/')
    response = httpx.Response(429, request=request, headers={'Retry-After': '86400'})
    limited = AsyncMock(side_effect=httpx.HTTPStatusError('limit', request=request, response=response))
    monkeypatch.setattr(pirelli, 'fetch', limited)
    monkeypatch.setattr(pirelli, 'circuit_records', AsyncMock(return_value={'firstRace': 1970}))
    with pytest.raises(RuntimeError, match='429'):
        await pirelli.refresh_profiles(2026)
    with pytest.raises(RuntimeError, match='Retry-After'):
        await pirelli.refresh_profiles(2026)
    assert limited.await_count == 1
    status = (await operations.diagnostics())['sources']
    assert status['pirelli']['affected_rounds'] == [1]
    assert status['pirelli']['state'] == 'partial'
    assert status['pirelli']['oldest_age_seconds'] is not None
    assert 'press.pirelli.com' in status['cooldowns']
    profile = (await pirelli.get_profile(2026, 1))['profile']
    assert profile['firstRace'] == 1970 and profile['recordsUpdated']
    assert profile['dataStatus'] == 'partial' and not profile['compounds']


async def test_cached_article_and_metric_dates(monkeypatch):
    schedule(monkeypatch)
    article = 'https://press.pirelli.com/test/'
    calls = []

    async def fetch(client, url, *args):
        calls.append(url)
        if '?h=1' in url:
            return f'<a class="text_latestnews_more" href="{article}">Test</a>'.encode()
        if url == article:
            meta = {'@type': 'Article', 'keywords': ['2026 Test Grand Prix'],
                    'datePublished': '2026-03-05', 'inLanguage': 'en'}
            return (f'<script type="application/ld+json">{json.dumps(meta)}</script>'
                    '<div class="textblock"><p>C1 as Hard, C2 as Medium, C3 as Soft.</p></div>'
                    '<a data-filename="preview-en.jpg" data-sourcepath="https://content.presspage.com/preview-en.jpg"></a>').encode()
        return b'preview'

    monkeypatch.setattr(pirelli, 'fetch', fetch)
    monkeypatch.setattr(pirelli, 'circuit_records', AsyncMock(return_value={'firstRace': 1970}))
    monkeypatch.setattr(pirelli, 'parse_infographic', lambda *_: {'ratings': [{'label': 'Test', 'value': 3}]})
    await pirelli.refresh_profiles(2026)
    await pirelli.refresh_profiles(2026)
    assert calls.count(article) == 1
    profile = (await pirelli.get_profile(2026, 1))['profile']
    assert profile['compoundsUpdated'] and profile['ratingsUpdated'] and profile['recordsUpdated']
    assert profile['dataStatus'] == 'complete'
    assert pirelli.source_status()['affected_rounds'] == []


async def test_delivery_metrics_split_channels_and_cancellation_reasons(db_session):
    now = time.time()
    await queue.enqueue('telegram', 'text', None, [(i, 'UTC') for i in range(1, 8)], now + 60)
    await queue.enqueue('push', '', None, [(1, 'UTC')], now + 60, payload={}, channel='webpush', initial_status='failed')
    await db_session.conn.executemany("""UPDATE telegram_deliveries SET status=?,error=?,updated=?
            WHERE event_key='telegram' AND telegram_id=?""", [
        ('sent', None, now, 1),
        ('sent', None, now - 8*86400, 2),
        ('cancelled', 'preference_changed', now, 3),
        ('cancelled', 'schedule_changed', now, 4),
        ('retry', 'rate_limited', now - 8*86400, 5),
        ('unknown', 'delivery_not_confirmed', now, 6),
    ])
    await db_session.conn.commit()
    deliveries = (await operations.diagnostics())['deliveries']
    assert deliveries['telegram'] == dict(queued=2, sent=1, cancelled_preferences=1, cancelled_other=1,
                                           failed=0, unknown=1, blocked=0, expired=0)
    assert deliveries['webpush']['failed'] == 1
