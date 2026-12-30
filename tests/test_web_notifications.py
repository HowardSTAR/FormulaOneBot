import json
import sys
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from app.services import web_notifications as service
from tests.support import subscription


@pytest.mark.asyncio
async def test_home_unread_is_private_and_read_only(store):
    import httpx
    from fastapi import FastAPI
    from app.api import web_notifications_api as api
    async with store.connection() as conn:
        await conn.execute('DELETE FROM web_notification_members WHERE user_id=1')
        await conn.executemany("INSERT INTO web_notifications(user_id,event_key,title,body,url,created_at) VALUES(?,?,'Title','Private','/',?)", [(1,'race:1',time.time()),(2,'race:2',time.time()),(1,'admin-error:critical:test',time.time())])
        await conn.commit()
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.require_hybrid_user_id] = lambda: 1
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        response = await client.get('/api/web-notifications/unread-count')
        assert response.json() == {'unread':1}
        async with store.connection() as conn:
            assert (await (await conn.execute('SELECT COUNT(*) FROM web_notification_members WHERE user_id=1')).fetchone())[0] == 0
            assert (await (await conn.execute('SELECT COUNT(*) FROM web_notifications WHERE read_at IS NOT NULL')).fetchone())[0] == 0
            await conn.execute("UPDATE users SET role='admin' WHERE id=1")
            await conn.commit()
        assert (await client.get('/api/web-notifications/unread-count')).json() == {'unread':2}
        app.dependency_overrides.clear()
        assert (await client.get('/api/web-notifications/unread-count')).status_code in {401,403}

@pytest_asyncio.fixture
async def store(tmp_path, monkeypatch):
    from app.db import Database
    monkeypatch.setattr(service, "db", Database(sqlite_only=True, db_path=tmp_path/"notifications.db"))
    monkeypatch.setattr('app.services.telegram_outbox.db', service.db)
    async with service.connection() as conn:
        await conn.executescript("""CREATE TABLE users(id INTEGER PRIMARY KEY,archived_at TEXT,role TEXT DEFAULT 'user',timezone TEXT DEFAULT 'UTC',notify_before INTEGER DEFAULT 60,notify_before_mask INTEGER,reminder_sessions INTEGER DEFAULT 31,language TEXT,results_spoiler INTEGER DEFAULT 0);
        INSERT INTO users(id,archived_at) VALUES(1,NULL),(2,NULL);
        CREATE TABLE favorite_drivers(user_id INTEGER,driver_code TEXT);
        CREATE TABLE favorite_teams(user_id INTEGER,constructor_name TEXT);
        INSERT INTO favorite_drivers VALUES(1,'NOR');""")
        from app.migrations.companion import upgrade
        await upgrade(conn)
        await conn.execute('ALTER TABLE users ADD COLUMN telegram_id INTEGER')
        await conn.execute('CREATE TABLE group_chats(chat_id INTEGER PRIMARY KEY)')
        await service.initialize(conn)
        from app.services.telegram_outbox import SCHEMA
        await conn.executescript(SCHEMA)
        await conn.execute("CREATE TABLE race_predictions(user_id INTEGER,season INTEGER,round INTEGER)")
        await conn.executemany("INSERT INTO web_notification_members VALUES(?,?)",[(1,time.time()),(2,time.time())])
        await conn.execute("INSERT INTO web_push_subscriptions VALUES(1,1,?,?,?)",(subscription()["endpoint"],json.dumps(subscription()),time.time()))
        await conn.commit()
    return service


@pytest.mark.asyncio
async def test_inbox_reminder_clock_uses_persisted_start_not_delivery_time(store):
    from app.api.web_notifications_api import inbox
    from datetime import datetime, timezone
    start = 1791534600.0
    await store.publish('reminder:2026:17:sprint_quali:60', 'Скоро сессия', 'Через 59 мин.', '/race-details?season=2026&round=17', user_id=1, expires=start)
    await store.publish('reminder:2026:16:race:15', 'Legacy', 'Старое сообщение', '/', user_id=1)
    result = await inbox(before=0, user_id=1, category='reminders')
    by_title = {item['title']: item for item in result['items']}
    assert by_title['Скоро сессия']['reminder'] == {'kind': 'sprint_quali', 'start_utc': datetime.fromtimestamp(start, timezone.utc).isoformat(), 'duration_minutes': 60}
    assert by_title['Legacy']['reminder']['start_utc'] is None
    assert all('expires' not in item and 'event_key' not in item for item in result['items'])
    assert not (await inbox(before=0, user_id=2, category='reminders'))['items']


@pytest.mark.asyncio
async def test_weekly_recap_appears_in_results_and_queues_web_push(store):
    from app.api.web_notifications_api import inbox
    from app.services import telegram_outbox
    await store.publish('weekly-race:2026-10-05', 'Итоги заезда недели', 'Победитель: Pilot',
                        '/community?weekly=previous', expires=time.time()+3600)
    await store.publish('weekly-race:2026-10-05', 'Duplicate', 'Duplicate', '/community')
    await store.dispatch_push(not_before=0)
    items = (await inbox(before=0, user_id=1, category='results'))['items']
    assert len(items) == 1 and items[0]['historical_snapshot']
    parts = urlsplit(items[0]['url'])
    assert parts.path == '/community'
    assert parse_qs(parts.query)['weekly'] == ['previous']
    assert len(parse_qs(parts.query)['nb'][0]) == 32
    async with telegram_outbox.connection() as conn:
        payloads = await (await conn.execute("SELECT payload FROM delivery_payloads WHERE channel='webpush'")).fetchall()
    assert len(payloads) == 1
    assert json.loads(payloads[0][0])['data']['url'] == items[0]['url']


@pytest.mark.parametrize('key,expires', [('results:2026:17', 100), ('reminder:2026:17:unknown:60', 100)])
def test_non_session_messages_have_no_reminder_clock(key, expires):
    from app.api.web_notifications_api import reminder_metadata
    assert reminder_metadata(key, expires) is None

@pytest.mark.parametrize("endpoint", ["http://fcm.googleapis.com/a", "https://127.0.0.1/a", "https://fcm.googleapis.com.attacker.test/a", "https://fcm.googleapis.com:8000/a", "https://user@fcm.googleapis.com/a"])
def test_rejects_ssrf_endpoints(endpoint):
    with pytest.raises(ValueError): service.validate_subscription(subscription(endpoint))

def test_validates_key_sizes():
    service.validate_subscription(subscription())
    data = subscription(); data["keys"]["auth"] = "a"
    with pytest.raises(ValueError): service.validate_subscription(data)


@pytest.mark.asyncio
async def test_web_multiple_intervals_independent_deduplicated_and_empty(store, monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock
    from app.session_reminders import interval_mask
    baseline = time.time()
    start = baseline + 1440 * 60
    monkeypatch.setattr(store, 'dispatch_push', AsyncMock())
    monkeypatch.setattr('app.f1_data.get_season_schedule_short_async', AsyncMock(return_value=[dict(round=16, event_name='Test', race_start_utc=datetime.fromtimestamp(start, timezone.utc).isoformat())]))
    async with store.connection() as conn:
        await conn.execute('UPDATE web_notification_members SET joined_at=?', (baseline-5,))
        await conn.execute('UPDATE users SET notify_before_mask=? WHERE id=1', (interval_mask([15,60,1440]),))
        await conn.execute('UPDATE users SET notify_before_mask=0 WHERE id=2')
        await conn.commit()
    for minutes in (1440,120,60,30,15):
        # Poll just after the due time, not at a float/microsecond boundary.
        monkeypatch.setattr(store.time, 'time', lambda minutes=minutes: start-minutes*60+1)
        await store.poll_web_notifications(not_before=baseline-10)
        await store.poll_web_notifications(not_before=baseline-10)
    async with store.connection() as conn:
        rows = await (await conn.execute('SELECT user_id,event_key,title,body FROM web_notifications ORDER BY id')).fetchall()
    assert [(row['user_id'], int(row['event_key'].split(':')[4])) for row in rows] == [(1,1440),(1,60),(1,15)]


@pytest.mark.asyncio
async def test_pending_push_removed_interval_is_cancelled(store, monkeypatch):
    from app.services.delivery_adapters import dispatch_push
    monkeypatch.setitem(sys.modules, 'pywebpush', SimpleNamespace(webpush=lambda **kwargs: pytest.fail('Push must not be sent'), WebPushException=Exception))
    async with store.connection() as conn:
        key = store.subscription_key(await (await conn.execute('SELECT * FROM web_push_subscriptions')).fetchone())
        await conn.execute('UPDATE users SET notify_before_mask=1 WHERE id=1')
        await conn.commit()
    result = await dispatch_push({'telegram_id': 1}, {'subscription_key':key,'event_key': 'reminder:2026:16:race:60'})
    assert result[:2] == ('cancelled','preference_changed')


@pytest.mark.asyncio
async def test_session_reminders_filter_and_no_backfill(store, monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock
    import app.f1_data as f1
    now = time.time()
    async with store.connection() as conn:
        await conn.execute("UPDATE users SET reminder_sessions=CASE id WHEN 1 THEN 1 ELSE 0 END, language='en'")
        await conn.execute("UPDATE web_notification_members SET joined_at=?", (now-600,))
        await conn.commit()
    start = datetime.fromtimestamp(now+3600-10, timezone.utc).isoformat()
    old = datetime.fromtimestamp(now-86400, timezone.utc).isoformat()
    schedule = [{"round": 1, "event_name": "Test", "practice1_start_utc": start, "quali_start_utc": start, "race_start_utc": old}]
    monkeypatch.setattr(f1, "get_season_schedule_short_async", AsyncMock(return_value=schedule))
    monkeypatch.setattr(store, "dispatch_push", AsyncMock())
    await store.poll_web_notifications(not_before=now-60)
    await store.poll_web_notifications(not_before=now-60)
    async with store.connection() as conn:
        rows = await (await conn.execute("SELECT user_id,event_key,title,body FROM web_notifications")).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == 1 and ":practice1:" in rows[0][1]
    assert rows[0]["title"] == "Session starting soon"
    assert "Free Practice 1 starting soon" in rows[0]["body"]


@pytest.mark.asyncio
async def test_disabled_session_drops_pending_push(store, monkeypatch):
    sent = []
    monkeypatch.setenv("WEB_PUSH_PUBLIC_KEY", "test")
    monkeypatch.setenv("WEB_PUSH_PRIVATE_KEY", "test")
    monkeypatch.setenv("WEB_PUSH_SUBJECT", "mailto:test@example.com")
    monkeypatch.setitem(sys.modules, "pywebpush", SimpleNamespace(webpush=lambda **kw: sent.append(kw), WebPushException=type("WebPushException", (Exception,), {})))
    await store.publish("reminder:2026:1:quali:60", "Soon", "Soon", "/notifications", user_id=1)
    async with store.connection() as conn:
        await conn.execute("UPDATE users SET reminder_sessions=0 WHERE id=1")
        await conn.commit()
    await store.dispatch_push(not_before=time.time()-60)
    assert sent == []
    async with store.connection() as conn:
        assert (await (await conn.execute("SELECT done FROM web_push_outbox")).fetchone())[0] == 1

@pytest.mark.asyncio
async def test_deduplication_personalization_and_queue(store):
    for _ in range(2):
        await store.publish("race:1", "Race", "<b>Results</b>", "/race-results", rows=[{"code":"NOR","name":"Norris","team":"McLaren","position":1}])
    async with store.connection() as conn:
        rows = await (await conn.execute("SELECT user_id,body FROM web_notifications ORDER BY user_id")).fetchall()
        assert len(rows)==2
        assert "Ваше избранное" in rows[0][1] and "Ваше избранное" not in rows[1][1]
        assert "<b>" not in rows[0][1]
        assert (await (await conn.execute("SELECT COUNT(*) FROM web_push_outbox")).fetchone())[0]==1

@pytest.mark.asyncio
async def test_restart_keeps_queued_push_within_ttl(store,monkeypatch):
    sent=[]
    monkeypatch.setenv("WEB_PUSH_PUBLIC_KEY","test"); monkeypatch.setenv("WEB_PUSH_PRIVATE_KEY","test"); monkeypatch.setenv("WEB_PUSH_SUBJECT","mailto:test@example.com")
    monkeypatch.setitem(sys.modules,"pywebpush",SimpleNamespace(webpush=lambda **kw:sent.append(kw),WebPushException=type("WebPushException",(Exception,),{})))
    await store.publish("old", "Old", "Old", "/notifications")
    baseline=time.time()
    await store.publish("new", "New", "New", "/notifications")
    await store.dispatch_push(not_before=baseline)
    await store.dispatch_push(not_before=baseline)
    assert len(sent)==2 and {json.loads(item['data'])['title'] for item in sent}=={'Old','New'}
    async with store.connection() as conn:
        assert (await (await conn.execute("SELECT COUNT(*) FROM web_notifications")).fetchone())[0]==4

@pytest.mark.asyncio
async def test_legacy_attempt_and_expired_reminder_are_not_replayed(store,monkeypatch):
    from app.services.telegram_outbox import delivery_counts
    await store.publish('legacy','Legacy','Body','/notifications')
    await store.publish('reminder:2026:1:quali:5','Soon','Body','/notifications',expires=time.time()-1)
    async with store.connection() as conn:
        await conn.execute("UPDATE web_push_outbox SET attempts=1 WHERE notification_id IN (SELECT id FROM web_notifications WHERE event_key='legacy')")
        key = store.subscription_key(await (await conn.execute('SELECT * FROM web_push_subscriptions')).fetchone())
        ids = await (await conn.execute('SELECT notification_id,subscription_id FROM web_push_outbox ORDER BY notification_id')).fetchall()
        await conn.commit()
    await store.dispatch_push(not_before=time.time())
    assert await delivery_counts(f'webpush:{ids[0][0]}:{ids[0][1]}:{key}') == {'unknown':1}
    assert await delivery_counts(f'webpush:{ids[1][0]}:{ids[1][1]}:{key}') == {'expired':1}


@pytest.mark.asyncio
async def test_inbox_and_read_are_scoped_to_account(store):
    from app.api.web_notifications_api import inbox,mark_read,ReadBody
    await store.publish("one","Title","Body","/notifications")
    own=await inbox(before=0,user_id=1)
    assert len(own["items"])==1 and own["unread"]==1
    await mark_read(ReadBody(through_id=999),user_id=1)
    assert (await inbox(before=0,user_id=1))["unread"]==0
    assert (await inbox(before=0,user_id=2))["unread"]==1


@pytest.mark.asyncio
async def test_inbox_categories_keep_private_counts_and_historical_context(store):
    from app.api.web_notifications_api import inbox
    async with store.connection() as conn:
        await conn.executemany(
            "INSERT INTO web_notifications(user_id,event_key,title,body,url,created_at) VALUES(?,?,'Title','Body',?,?)",
            [(1, 'race:15', '/race-results?season=2026&round=15', time.time()),
             (1, 'prediction:15', '/predictions?tab=history', time.time()),
             (1, 'weekly-overtaken:2026-10-05:1', '/race-game?weekly=1', time.time()),
             (1, 'reminder:15', '/race-details?round=15', time.time()),
             (2, 'race:other', '/race-results?round=1', time.time()),
             (1, 'admin-error:critical:secret', '/admin', time.time())],
        )
        await conn.commit()
    race = await inbox(before=0, user_id=1, category='results')
    assert race['unread'] == 2
    assert len(race['items']) == 2 and all(item['historical_snapshot'] is True for item in race['items'])
    predictions = await inbox(before=0, user_id=1, category='predictions')
    assert predictions['unread'] == 1 and predictions['items'][0]['historical_snapshot'] is True
    reminders = await inbox(before=0, user_id=1, category='reminders')
    assert len(reminders['items']) == 1 and reminders['items'][0]['historical_snapshot'] is False
    assert not (await inbox(before=0, user_id=1, category='admin'))['items']
    from app.api.web_notifications_api import mark_read, ReadBody
    await mark_read(ReadBody(category='results', through_id=race['items'][0]['id']), user_id=1)
    assert (await inbox(before=0, user_id=1, category='results'))['unread'] == 0
    assert (await inbox(before=0, user_id=1))['unread'] == 2
    assert (await inbox(before=0, user_id=2))['unread'] == 1
    await mark_read(ReadBody(through_id=999), user_id=1)
    async with store.connection() as conn:
        assert (await (await conn.execute("SELECT read_at FROM web_notifications WHERE event_key LIKE 'admin-error:%'")).fetchone())[0] is None


@pytest.mark.asyncio
async def test_device_status_is_bound_to_account(store):
    from app.api.web_notifications_api import subscription_status, EndpointBody
    body = EndpointBody(endpoint='https://example.test/abc')
    async with store.connection() as conn:
        await conn.execute("INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at) VALUES(1,?,'{}',?)", (body.endpoint, time.time()))
        await conn.commit()
    assert await subscription_status(body, user_id=1) == {'subscribed': True}
    assert await subscription_status(body, user_id=2) == {'subscribed': False}


@pytest.mark.asyncio
async def test_web_merges_forecast_and_session_and_corrects_old_inbox_after_move(db_session):
    from datetime import datetime, timedelta, timezone
    from app.api.web_notifications_api import inbox
    from app.services.schedule_changes import observe
    from app.services.session_alerts import forecast_note

    now = datetime.now(timezone.utc)
    start = now + timedelta(hours=2)
    users = [(50001, 120, "web"), (50002, 60, "web")]
    await db_session.conn.executemany(
        "INSERT INTO users(telegram_id,notify_before,notification_channel) VALUES(?,?,?)", users,
    )
    async with db_session.conn.execute("SELECT id FROM users WHERE telegram_id>=50001 AND telegram_id<=50002 ORDER BY telegram_id") as cursor:
        first, second = [row[0] for row in await cursor.fetchall()]
    await db_session.conn.executemany(
        "INSERT INTO web_notification_members VALUES(?,?)", [(first, time.time()-1), (second, time.time()-1)],
    )
    await db_session.conn.commit()
    event = dict(season=now.year, round=8, event_name="Example Grand Prix", quali_start_utc=start.isoformat())
    key = f"reminder:{now.year}:8:quali:120"
    closing = f"prediction-closing:{now.year}:8"
    await observe(now.year, [event], now)
    for order in ('session', 'closing'):
        if order == 'session':
            await service.publish(key, 'Qualifying', 'Starts soon', '/race-details', user_id=first,
                                  expires=start.timestamp(), forecast=True)
        else:
            await service.publish(closing, 'Deadline', 'Submit a prediction', '/predictions',
                                  expires=start.timestamp(), merge_session=(event, 'quali', 120, key))
    first_items = (await inbox(before=0, user_id=first, category='all'))['items']
    second_items = (await inbox(before=0, user_id=second, category='all'))['items']
    assert len(first_items) == len(second_items) == 1
    assert first_items[0]['prediction_url'] == '/predictions?tab=form'
    assert second_items[0]['title'] == 'Deadline'

    await db_session.conn.execute("""INSERT INTO race_predictions
        (user_id,season,round,pole_driver,winner_driver,second_driver,third_driver,
         fourth_driver,fifth_driver,fastest_lap_driver,first_retirement_driver,safety_car)
        VALUES(?,?,8,'A','A','B','C','D','E','F','G',0)""", (first, now.year))
    await db_session.conn.commit()
    saved = (await inbox(before=0, user_id=first, category='all'))['items'][0]
    assert 'prediction_url' not in saved and forecast_note('ru') not in saved['body']

    updated_start = start + timedelta(hours=2)
    await observe(now.year, [dict(event, quali_start_utc=updated_start.isoformat())], now+timedelta(seconds=1))
    item = (await inbox(before=0, user_id=first, category='all'))['items'][0]
    assert item['reminder']['start_utc'] == updated_start.isoformat()
    assert 'новое время старта' in item['title']


async def test_push_cannot_follow_reused_subscription_id(store, monkeypatch):
    from app.services.delivery_adapters import dispatch_push
    monkeypatch.setitem(sys.modules, 'pywebpush', SimpleNamespace(webpush=lambda **kw: pytest.fail("unexpected push"), WebPushException=Exception))
    async with store.connection() as conn:
        old = await (await conn.execute("SELECT * FROM web_push_subscriptions")).fetchone()
        await conn.execute("DELETE FROM web_push_subscriptions")
        await conn.execute("INSERT INTO web_push_subscriptions VALUES (1,2,?,?,?)",
                           (old["endpoint"],old["subscription"],time.time()))
        await conn.commit()
    result = await dispatch_push({"telegram_id":1}, {"event_key":"old", "subscription_key":store.subscription_key(old)})
    assert result[:2] == ("cancelled","subscription_changed")


@pytest.mark.asyncio
@pytest.mark.parametrize('code,status', [(403,'failed'), (410,'blocked'), (429,'retry'), (503,'unknown')])
async def test_push_provider_error_is_redacted_and_independent_of_telegram(store, monkeypatch, code, status):
    from app.services.telegram_outbox import set_private_block
    await set_private_block(1, True)
    for name in ('PUBLIC_KEY', 'PRIVATE_KEY', 'SUBJECT'):
        monkeypatch.setenv('WEB_PUSH_' + name, 'test')

    class PushError(Exception):
        response = SimpleNamespace(status_code=code, headers={}, text=json.dumps({
            'reason': 'InvalidKey https://example.com/private', 'endpoint': 'secret_value'}))

    def reject(**kwargs):
        raise PushError()

    monkeypatch.setitem(sys.modules, 'pywebpush', SimpleNamespace(webpush=reject, WebPushException=PushError))
    await store.publish('example', 'Title', 'Text', '/notifications', user_id=1)
    await store.dispatch_push(not_before=0)
    async with store.connection() as conn:
        row = await (await conn.execute('SELECT status,error FROM telegram_deliveries')).fetchone()
        assert row[0] == status
        assert row[1].endswith(f'HTTP {code} InvalidKey [URL]')
        assert 'secret_value' not in row[1]
        assert (await (await conn.execute('SELECT COUNT(*) FROM web_push_subscriptions')).fetchone())[0] == int(code != 410)


async def test_notification_json_queries_with_full_schema(db_session):
    """Exercise JSON array joins and per-user reminder metadata on either backend."""
    from app.api.web_notifications_api import inbox
    from app.db import get_or_create_user

    uid = await get_or_create_user(9000000001)
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE users SET reminder_sessions=31,notification_topics=31 WHERE id=?", (uid,))
        await conn.execute("INSERT INTO web_notification_members VALUES(?,0)", (uid,))
        await conn.execute("INSERT INTO favorite_drivers VALUES(?,'NOR')", (uid,))
    await service.publish('reminder:2026:17:sprint_quali:60', 'Session', 'Soon', '/race-details',
                          user_id=uid, expires=1791534600.0)
    await service.publish('weekly-race:2026-10-05', 'Recap', 'Results', '/community',
                          rows=[dict(code='NOR', name='Pilot', position=1)])
    reminders = (await inbox(before=0, user_id=uid, category='reminders'))['items']
    assert reminders[0]['reminder']['kind'] == 'sprint_quali'
    results = (await inbox(before=0, user_id=uid, category='results'))['items']
    assert 'Pilot' in results[0]['body']
