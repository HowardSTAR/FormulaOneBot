import base64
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

@pytest.fixture
def vapid(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / 'test.pem'
    path.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
    public = base64.urlsafe_b64encode(private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).decode().rstrip('=')
    monkeypatch.setenv('WEB_PUSH_SUBJECT', 'mailto:test@example.com')
    monkeypatch.setenv('WEB_PUSH_PRIVATE_KEY', str(path))
    monkeypatch.setenv('WEB_PUSH_PUBLIC_KEY', public)
    return public


def test_push_key_must_match_signer(vapid, monkeypatch, tmp_path):
    monkeypatch.setenv('WEB_PUSH_PUBLIC_KEY', 'outdated')
    assert service.push_config() == {'enabled': True, 'public_key': vapid}
    monkeypatch.setenv('WEB_PUSH_SUBJECT', 'invalid')
    assert not service.push_config()['enabled']
    monkeypatch.setenv('WEB_PUSH_SUBJECT', 'mailto:test@example.com')
    (tmp_path / 'test.pem').write_bytes(b'invalid')
    assert service.push_config() == {'enabled': False, 'public_key': ''}


@pytest_asyncio.fixture
async def store(db_session):
    async with db_session.transaction() as conn:
        await conn.execute("""INSERT INTO users(id,telegram_id,timezone,notify_before,reminder_sessions)
                              VALUES(1,111,'UTC',60,31),(2,222,'UTC',60,31)""")
        await conn.execute("INSERT INTO favorite_drivers VALUES(1,'NOR')")
        await conn.executemany("INSERT INTO web_notification_members VALUES(?,?)",[(1,time.time()),(2,time.time())])
        await conn.execute("INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at) VALUES(1,?,?,?)",
                           (subscription()["endpoint"], json.dumps(subscription()), time.time()))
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
@pytest.mark.parametrize("kind,minutes,route", [
    ("quali", 61, "quali-results"), ("sprint_quali", 46, "sprint-quali-results"), ("sprint", 31, "sprint-results"),
])
async def test_inbox_finishes_only_the_session_with_published_results(store, kind, minutes, route):
    from datetime import datetime, timezone
    from app.api.web_notifications_api import inbox

    year = datetime.now(timezone.utc).year
    start = time.time() - minutes * 60
    await store.publish(f"reminder:{year}:16:{kind}:60", "Soon", "Soon", "/race-details", user_id=1, expires=start)
    await store.publish(f"{year}:15:{route}", "Other round", "Results", "/results")
    before = (await inbox(before=0, user_id=1, category="reminders"))["items"][0]
    assert not before["reminder"].get("finished")
    await store.publish(f"{year}:16:{route}", "This round", "Results", "/results")
    after = (await inbox(before=0, user_id=1, category="reminders"))["items"][0]
    assert after["reminder"]["finished"] is True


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
        await store.poll_web_notifications(not_before=start-minutes*60+0.5)
        await store.poll_web_notifications(not_before=start-minutes*60+0.5)
    async with store.connection() as conn:
        rows = await (await conn.execute('SELECT user_id,event_key,title,body FROM web_notifications ORDER BY id')).fetchall()
    assert [(row['user_id'], int(row['event_key'].split(':')[4])) for row in rows] == [(1,1440),(1,60),(1,15)]


async def test_preseason_web_reminder_matches_start_and_locale(store, monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock

    start = time.time() + 15 * 60 - 1
    event = dict(is_testing=True, round=1, event_name="Testing day", location="Sakhir",
                 race_start_utc=datetime.fromtimestamp(start, timezone.utc).isoformat())
    monkeypatch.setattr('app.f1_data.get_season_schedule_short_async', AsyncMock(return_value=[event]))
    monkeypatch.setattr(store, 'dispatch_push', AsyncMock())
    async with store.connection() as conn:
        await conn.execute("UPDATE web_notification_members SET joined_at=0")
        await conn.execute("UPDATE users SET notify_before=15,language=CASE WHEN id=1 THEN 'en' ELSE 'ru' END")
        await conn.commit()
    await store.poll_web_notifications(not_before=0)
    async with store.connection() as conn:
        en, ru = await (await conn.execute('SELECT body FROM web_notifications ORDER BY user_id')).fetchall()
    assert 'Pre-season testing' in en['body'] and 'In 15 min' in en['body']
    assert 'Предсезонные тесты' in ru['body'] and 'Через 15 мин.' in ru['body']
    assert '<tg-time' not in en['body'] and '<tg-time' not in ru['body']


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
async def test_disabled_session_drops_pending_push(store, monkeypatch, vapid):
    sent = []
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

@pytest.mark.parametrize("hidden", [0, 1])
async def test_english_classification_push_respects_spoilers(store, monkeypatch, vapid, hidden):
    sent = []
    monkeypatch.setitem(sys.modules, "pywebpush", SimpleNamespace(
        webpush=lambda **kw: sent.append(json.loads(kw["data"])),
        WebPushException=type("WebPushException", (Exception,), {}),
    ))
    async with store.connection() as conn:
        await conn.execute("UPDATE users SET notification_channel='web',language='en',results_spoiler=? WHERE id=1",
                           (hidden,))
        await conn.commit()
    rows = [dict(position=1, code='NOR', name='Norris', team='McLaren', points=25)]
    for _ in range(2):
        assert await store.classification(2026, 8, 'Test GP · Итоги гонки', 'race-results', rows,
                                          english_title='Test GP · Race results')
        await store.dispatch_push(not_before=0)
    push, = sent
    assert push['title'] == 'Test GP · Race results'
    if hidden:
        assert push['body'] == 'Results are available in the app.'
    else:
        assert '⭐ Your favorites\nP1 · Norris · McLaren' in push['body']


@pytest.mark.asyncio
async def test_restart_keeps_queued_push_within_ttl(store,monkeypatch,vapid):
    sent=[]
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
@pytest.mark.parametrize('kind', ['quali', 'sprint_quali'])
async def test_web_merges_forecast_and_session_and_corrects_old_inbox_after_move(db_session, kind):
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
    event = dict(season=now.year, round=8, event_name="Example Grand Prix", **{f"{kind}_start_utc": start.isoformat()})
    key = f"reminder:{now.year}:8:{kind}:120"
    closing = f"prediction-closing:{now.year}:8" + (":sprint" if kind == "sprint_quali" else "")
    await observe(now.year, [event], now)
    for order in ('session', 'closing'):
        if order == 'session':
            await service.publish(key, 'Qualifying', 'Starts soon', '/race-details', user_id=first,
                                  expires=start.timestamp(), forecast=True)
        else:
            await service.publish(closing, 'Deadline', 'Submit a prediction', '/predictions',
                                  expires=start.timestamp(), merge_session=(event, kind, 120, key))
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
    if kind == 'sprint_quali':
        partial = (await inbox(before=0, user_id=first, category='all'))['items'][0]
        assert partial['prediction_url'] == '/predictions?tab=form'
        await db_session.conn.execute("UPDATE race_predictions SET sprint_pole_driver='A',sprint_winner_driver='B'")
        await db_session.conn.commit()
    saved = (await inbox(before=0, user_id=first, category='all'))['items'][0]
    assert 'prediction_url' not in saved and forecast_note('ru', kind) not in saved['body']

    updated_start = start + timedelta(hours=2)
    await observe(now.year, [dict(event, **{f"{kind}_start_utc": updated_start.isoformat()})], now+timedelta(seconds=1))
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
@pytest.mark.parametrize('code,status', [(400,'failed'), (401,'failed'), (403,'failed'), (410,'blocked'), (429,'retry'), (503,'unknown')])
async def test_push_provider_error_is_redacted_and_independent_of_telegram(store, monkeypatch, code, status, vapid):
    from app.services.telegram_outbox import set_private_block
    await set_private_block(1, True)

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
    if code in {401, 403}:
        from app.api.web_notifications_api import subscription_status, EndpointBody
        status = await subscription_status(EndpointBody(endpoint=subscription()['endpoint']), user_id=1)
        assert status == {'subscribed': True, 'delivery_error': True}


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

@pytest.mark.asyncio
async def test_push_channel_and_registration_are_explicit_and_account_scoped(db_session, vapid):
    from app.api.web_notifications_api import subscribe, inbox, SubscriptionBody, subscription_status, EndpointBody
    from fastapi import HTTPException

    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO users(id,telegram_id,notification_channel) VALUES(1,111,'telegram'),(2,222,'inbox')")
    sub = subscription()
    body = dict(endpoint=sub['endpoint'], **sub['keys'])
    await subscribe(SubscriptionBody(**body, application_server_key=vapid), user_id=1)
    assert (await inbox(before=0, user_id=1))['push']['channel'] == 'telegram'
    await service.publish('2026:15:race-results', 'Race', 'Text', '/race-results', user_id=1)
    await service.publish('prediction-open:2026:15', 'Open', 'Text', '/predictions', user_id=1)
    async with service.connection() as conn:
        assert (await (await conn.execute('SELECT COUNT(*) FROM web_notifications')).fetchone())[0] == 2
        assert not await (await conn.execute('SELECT 1 FROM web_push_outbox')).fetchone()
    with pytest.raises(HTTPException) as stale:
        await subscribe(SubscriptionBody(**body, application_server_key='old', switch_to_web=True), user_id=1)
    assert stale.value.status_code == 409
    assert (await inbox(before=0, user_id=1))['push']['channel'] == 'telegram'
    active = SubscriptionBody(**body, application_server_key=vapid, switch_to_web=True)
    with pytest.raises(HTTPException) as conflict:
        await subscribe(active, user_id=2)
    assert conflict.value.status_code == 409
    assert (await inbox(before=0, user_id=2))['push']['channel'] == 'inbox'
    await subscribe(active, user_id=1)
    assert (await inbox(before=0, user_id=1))['push']['channel'] == 'web'
    await service.publish('2026:16:race-results', 'Race', 'Text', '/race-results', user_id=1)
    await service.publish('prediction-open:2026:16', 'Open', 'Text', '/predictions', user_id=1)
    async with service.connection() as conn:
        queued = await (await conn.execute(
            "SELECT event_key FROM web_push_outbox o JOIN web_notifications n ON n.id=o.notification_id")).fetchall()
        assert {r[0] for r in queued} == {'2026:16:race-results', 'prediction-open:2026:16'}
    browser = EndpointBody(endpoint=sub['endpoint'], application_server_key='old')
    assert (await subscription_status(browser, user_id=1))['needs_refresh']
    assert await subscription_status(browser, user_id=2) == {'subscribed': False}


@pytest.mark.asyncio
async def test_rejected_vapid_subscription_is_retired_without_affecting_other_devices(store, monkeypatch, vapid):
    from app.api.web_notifications_api import subscription_status, EndpointBody
    class Mismatch(Exception):
        response = SimpleNamespace(status_code=400, text='{"reason":"VapidPkHashMismatch"}')

    def send(**kwargs):
        if kwargs['subscription_info']['endpoint'] == subscription()['endpoint']:
            raise Mismatch()

    monkeypatch.setitem(sys.modules, 'pywebpush', SimpleNamespace(webpush=send, WebPushException=Mismatch))
    other = subscription('https://web.push.apple.com/second')
    async with store.connection() as conn:
        await conn.execute('INSERT INTO web_push_subscriptions VALUES(2,1,?,?,?)',
                           (other['endpoint'], json.dumps(other), time.time()))
        await conn.commit()
    await store.publish('2026:18:race-results', 'Title', 'Body', '/notifications')
    await store.dispatch_push(not_before=0)
    async with store.connection() as conn:
        statuses = await (await conn.execute('SELECT status FROM telegram_deliveries ORDER BY telegram_id')).fetchall()
        assert [row[0] for row in statuses] == ['blocked', 'sent']
    assert not (await subscription_status(EndpointBody(endpoint=subscription()['endpoint']), user_id=1))['subscribed']
    assert (await subscription_status(EndpointBody(endpoint=other['endpoint']), user_id=1))['subscribed']


@pytest.mark.asyncio
async def test_real_push_encoder_uses_browser_key_without_network(store, monkeypatch, vapid):
    import requests
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    browser = ec.generate_private_key(ec.SECP256R1()).public_key()
    sub = subscription('https://web.push.apple.com/test')
    sub['keys']['p256dh'] = base64.urlsafe_b64encode(browser.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).decode().rstrip('=')
    async with store.connection() as conn:
        await conn.execute('UPDATE web_push_subscriptions SET endpoint=?,subscription=?',
                           (sub['endpoint'], json.dumps(sub)))
        await conn.commit()
    sent = []
    def accept(url, **kwargs):
        sent.append((url, kwargs))
        return SimpleNamespace(status_code=201, text='', headers={})

    monkeypatch.setattr(requests, 'post', accept)
    monkeypatch.setenv('WEB_PUSH_PUBLIC_KEY', 'stale')
    await store.publish('2026:18:race-results', 'Title', 'Body', '/notifications')
    await store.dispatch_push(not_before=0)
    assert len(sent) == 1
    url, request = sent[0]
    assert url == sub['endpoint']
    assert 'k=' + store.push_config()['public_key'] in request['headers']['authorization']
    assert b'Title' not in request['data']
    async with store.connection() as conn:
        assert (await (await conn.execute('SELECT status FROM telegram_deliveries')).fetchone())[0] == 'sent'


@pytest.mark.asyncio
async def test_prediction_open_localized_push_respects_saved_picks_and_topics(db_session):
    async with db_session.transaction() as conn:
        await conn.execute("""INSERT INTO users(id,telegram_id,language,notification_channel,notification_topics)
            VALUES (1,111,'en','web',2),(2,222,'ru','web',2),(3,333,'en','web',4),(4,444,'ru','inbox',2)""")
        await conn.execute("INSERT INTO web_notification_members SELECT id,0 FROM users")
        await conn.execute("""INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at)
                             SELECT id,'https://push.test/' || id,'{}',0 FROM users""")
        await conn.execute("""INSERT INTO race_predictions(user_id,season,round,pole_driver,winner_driver,second_driver,
            third_driver,fourth_driver,fifth_driver,fastest_lap_driver,first_retirement_driver,safety_car)
            VALUES(2,2026,8,'ANT','ANT','VER','NOR','HAM','ALO','VER','SAI',0)""")
    for _ in range(2):
        await service.publish('prediction-open:2026:8', 'Прогнозы', 'Приём открыт', '/predictions?tab=form',
                              english=('Predictions', '<b>Open</b>'))
    async with db_session.transaction() as conn:
        inbox = await (await conn.execute('SELECT user_id, title, body FROM web_notifications ORDER BY user_id')).fetchall()
        assert [r[0] for r in inbox] == [1, 2, 4]
        assert tuple(inbox[0]) == (1, 'Predictions', 'Open')
        jobs = await (await conn.execute(
            'SELECT user_id FROM web_push_outbox o JOIN web_notifications n ON n.id=o.notification_id')).fetchall()
        assert [r[0] for r in jobs] == [1]


@pytest.mark.asyncio
async def test_separate_invite_push_checks_votes_before_delivery(store, monkeypatch, vapid):
    sent = []
    monkeypatch.setitem(sys.modules, 'pywebpush', SimpleNamespace(
        webpush=lambda **kwargs: sent.append(json.loads(kwargs['data'])),
        WebPushException=type('WebPushException', (Exception,), {}),
    ))
    async with store.connection() as conn:
        await conn.execute("UPDATE users SET language='en', notification_channel='web',notification_topics=6 WHERE id=1")
        await conn.commit()
    for _ in range(2):
        await store.publish('prediction-open:2026:15', 'Открытие', 'Уже можно', '/predictions?tab=form',
                            english=('Open', 'Submit predictions'))
        for number in (15, 16):
            await store.publish(f'voting-invite:2026:{number}', 'Оцените гонку', 'Голосование открыто',
                                f'/voting?season=2026&round={number}', english=('Rate the race', 'Voting is open'))
    async with store.connection() as conn:
        await conn.execute('INSERT INTO race_votes(user_id,season,round,rating) VALUES(1,2026,16,5)')
        await conn.commit()
    for _ in range(2):
        await store.dispatch_push(not_before=0)
    assert len(sent) == 2
    assert {item['url']: item['title'] for item in sent} == {
        '/predictions?tab=form': 'Open', '/voting?season=2026&round=15': 'Rate the race',
    }


async def test_poll_rechecks_pending_forecast_push_against_fresh_cancellation(store, monkeypatch, vapid):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock
    from app.services.schedule_changes import observe

    sent = []
    monkeypatch.setitem(sys.modules, 'pywebpush', SimpleNamespace(
        webpush=lambda **kwargs: sent.append(json.loads(kwargs['data'])),
        WebPushException=type('WebPushException', (Exception,), {}),
    ))
    async with store.connection() as conn:
        await conn.execute("UPDATE users SET notification_channel='web', notification_topics=2 WHERE id=1")
        await conn.commit()
    now = datetime.now(timezone.utc)
    start = now + timedelta(hours=2)
    event = {'round': 16, 'quali_start_utc': start.isoformat()}
    await observe(now.year, [event], now)
    for action in ('open', 'closing'):
        await store.publish(f'prediction-{action}:{now.year}:16', 'Old', 'Old deadline',
                            '/predictions', expires=start.timestamp())
    await store.publish('unrelated', 'Keep', 'Unrelated', '/notifications')
    event.update(qualifying_status='cancelled', quali_start_utc=None)
    monkeypatch.setattr('app.f1_data.get_season_schedule_short_async', AsyncMock(return_value=[event]))
    await store.poll_web_notifications(not_before=now.timestamp())
    assert [item['title'] for item in sent] == ['Keep']
    async with store.connection() as conn:
        cancelled = await (await conn.execute(
            "SELECT count(*) FROM telegram_deliveries WHERE status='cancelled' AND error='schedule_changed'"
        )).fetchone()
        assert cancelled[0] == 2


async def test_failed_membership_query_never_acknowledges_web_delivery(store, monkeypatch):
    from contextlib import asynccontextmanager

    connect = store.connection

    @asynccontextmanager
    async def unavailable():
        async with connect() as conn:
            execute = conn.execute
            monkeypatch.setattr(conn, 'execute', lambda *args: execute("SELECT 1 FROM missing_members_for_test"))
            yield conn

    with monkeypatch.context() as failed:
        failed.setattr(store, 'connection', unavailable)
        assert not await store.publish_safely('prediction-results:2026:16', 'Results', 'Text', '/predictions')
