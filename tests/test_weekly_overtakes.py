"""Weekly crossings and durable personal alerts; Telegram is always mocked."""
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app.db import Database
from app.services import weekly_race_overtakes as service, telegram_outbox as outbox
from app.services.engagement import weekly_period
from tests.support import replay, Clock, subscription

NOW = datetime(2026,10,5,12,tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def store(temp_db_path,monkeypatch):
    database = Database(temp_db_path)
    await database.connect()
    await database.init_tables()
    await database.conn.executemany('INSERT INTO users(telegram_id,timezone) VALUES(?,?)',[(1,'UTC'),(2,'Europe/Moscow'),(3,'UTC')])
    await database.conn.executemany('INSERT INTO reaction_leaderboard_profiles(telegram_id,display_name,leaderboard_opt_in) VALUES(?,?,1)',[(1,'One'),(2,'Two <fast>'),(3,'Three')])
    await database.conn.commit()
    monkeypatch.setattr(service,'db',database)
    monkeypatch.setattr(outbox,'db',database)
    monkeypatch.setattr(importlib.import_module('app.db'),'db',database)
    monkeypatch.setattr('app.utils.safe_send._apply_sound_preference',AsyncMock())
    monkeypatch.setenv('MINI_APP_URL','https://example.test')
    yield database
    await database.close()


async def score(store,who,ms,*,at=NOW,track=None,record=True):
    track = track or weekly_period(at)[0]['id']
    cursor = await store.conn.execute('INSERT INTO race_game_scores(telegram_id,time_ms,created_at,track_id) VALUES(?,?,?,?)',(who,ms,at.isoformat(),track))
    if record:
        await service.record_overtakes(store.conn,cursor.lastrowid)
    await store.conn.commit()
    return cursor.lastrowid


async def alerts(store):
    return await (await store.conn.execute('SELECT * FROM weekly_race_overtakes ORDER BY id')).fetchall()


@pytest_asyncio.fixture
async def device(store, monkeypatch):
    from app.services import web_notifications as web
    from cryptography.hazmat.primitives.asymmetric import ec

    sent = []
    clock = Clock(NOW)
    monkeypatch.setattr(outbox, 'time', clock)
    monkeypatch.setattr(service, 'time', clock)
    private = ec.generate_private_key(ec.SECP256R1())
    monkeypatch.setattr(web, 'push_credentials', lambda: (private, 'public', 'mailto:test@example.com'))
    monkeypatch.setitem(sys.modules, 'pywebpush', SimpleNamespace(
        webpush=lambda **kwargs: sent.append(json.loads(kwargs['data'])),
        WebPushException=type('WebPushException', (Exception,), {}),
    ))
    async with store.transaction() as conn:
        await conn.execute("UPDATE users SET notification_channel='web',notification_topics=8 WHERE id=1")
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0)")
        await conn.execute("""INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at)
                              VALUES(1,?,?,0)""", (subscription()['endpoint'], json.dumps(subscription())))
    return clock, sent


@pytest.mark.parametrize('channel,topics,history,tg,push', [
    ('web', 8, 1, 0, 1), ('telegram', 8, 1, 1, 0), ('inbox', 8, 1, 0, 0),
    ('web', 0, 0, 0, 0), ('telegram', 1, 0, 0, 0), ('inbox', 0, 0, 0, 0),
])
async def test_overtake_obeys_game_topic_and_channel(store, device, channel, topics, history, tg, push):
    clock, sent = device
    async with store.transaction() as conn:
        await conn.execute("UPDATE users SET notification_channel=?,notification_topics=? WHERE id=1", (channel, topics))
    await score(store, 1, 70000)
    await score(store, 2, 69000)
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 1
    for _ in range(2):
        await service.dispatch_overtakes(bot, now=clock.now)
        await outbox.drain(bot)
    assert bot.send_message.await_count == tg
    assert len(sent) == push
    if push:
        assert 'Two <fast>' in sent[0]['body'] and 'weekly=1' in sent[0]['url']
    assert (await (await store.conn.execute("SELECT COUNT(*) FROM web_notifications WHERE user_id=1")).fetchone())[0] == history
    assert bool((await service.personal_weekly(1, now=NOW))['alert_id']) == bool(topics & 8)


async def test_weekly_overtake_inbox_and_push_follow_recipient_language(store, device):
    clock, sent = device
    await score(store, 1, 70000)
    await score(store, 2, 69000)
    await service.dispatch_overtakes(None, now=clock.now)
    assert sent[0]['title'] == service.TITLE and 'Твоё время: 01:10.000' in sent[0]['body']
    async with store.transaction() as conn:
        await conn.execute("UPDATE users SET language='en' WHERE id=1")
    clock.advance(seconds=3600)
    await score(store, 3, 68000, at=clock.now)
    await service.dispatch_overtakes(None, now=clock.now)
    item, = await (await store.conn.execute("SELECT title,body FROM web_notifications WHERE user_id=1")).fetchall()
    assert item['title'] == sent[1]['title'] == 'Someone beat your weekly race time'
    assert item['body'] == sent[1]['body']
    assert 'Three — 01:08.000' in item['body'] and 'Your time: 01:10.000' in item['body']


async def test_push_cooldown_does_not_reuse_the_weekly_inbox_receipt(store, device, monkeypatch):
    clock, sent = device
    monkeypatch.setattr('app.utils.mini_app_links.mini_app_button', AsyncMock(return_value=None))
    await score(store, 1, 70000)
    await score(store, 2, 69000)
    await service.dispatch_overtakes(None, now=clock.now)
    assert len(sent) == 1
    clock.advance(seconds=1)
    await score(store, 3, 68000, at=clock.now)
    clock.advance(seconds=3598)
    await service.dispatch_overtakes(None, now=clock.now)
    assert len(sent) == 1
    clock.advance(seconds=1)
    await service.dispatch_overtakes(None, now=clock.now)
    assert len(sent) == 2 and 'Three' in sent[1]['body']
    assert (await (await store.conn.execute("SELECT COUNT(*) FROM web_notifications WHERE user_id=1")).fetchone())[0] == 1


@pytest.mark.parametrize('change', ['reclaimed', 'topic', 'channel', 'private', 'unsubscribe'])
async def test_overtake_push_rechecks_eligibility_at_delivery(store, device, monkeypatch, change):
    clock, sent = device
    await score(store, 1, 70000)
    await score(store, 2, 69000)
    with monkeypatch.context() as paused:
        paused.setattr(outbox, 'drain', AsyncMock())
        await service.dispatch_overtakes(None, now=clock.now)
    if change == 'reclaimed':
        await score(store, 1, 67000)
    else:
        async with store.transaction() as conn:
            await conn.execute({
                'topic': "UPDATE users SET notification_topics=0 WHERE id=1",
                'channel': "UPDATE users SET notification_channel='inbox' WHERE id=1",
                'private': "UPDATE reaction_leaderboard_profiles SET leaderboard_opt_in=0 WHERE telegram_id=2",
                'unsubscribe': "DELETE FROM web_push_subscriptions WHERE user_id=1",
            }[change])
    await outbox.drain()
    assert sent == []
    assert (await (await store.conn.execute("SELECT status FROM telegram_deliveries")).fetchone())[0] == 'cancelled'


async def test_failed_second_device_rolls_back_batch_and_cooldown(store, device, monkeypatch):
    clock, sent = device
    another = subscription('https://fcm.googleapis.com/fcm/send/another')
    async with store.transaction() as conn:
        await conn.execute("""INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at)
                              VALUES(1,?,?,0)""", (another['endpoint'], json.dumps(another)))
    await score(store, 1, 70000)
    await score(store, 2, 69000)
    original = service.queue_device_push
    calls = 0

    async def interrupt(job, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("interrupted")
        await original(job, **kwargs)

    with monkeypatch.context() as failed:
        failed.setattr(service, 'queue_device_push', interrupt)
        with pytest.raises(RuntimeError, match="interrupted"):
            await service.dispatch_overtakes(None, now=clock.now)
    assert not await (await store.conn.execute("SELECT 1 FROM telegram_deliveries")).fetchone()
    assert not await (await store.conn.execute("SELECT 1 FROM weekly_race_alert_cooldowns")).fetchone()
    assert not (await alerts(store))[0]['processed']
    for _ in range(2):
        await service.dispatch_overtakes(None, now=clock.now)
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_real_crossings_ties_self_slower_and_already_faster(store):
    async with store.transaction() as conn:
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0)")
    await score(store,1,70000)
    await score(store,2,70000)
    assert await alerts(store)==[]  # tie is not an overtake
    await score(store,2,69000)
    assert len(await alerts(store))==1
    await score(store,2,68000)
    await score(store,1,71000)
    assert len(await alerts(store))==1  # improving while already ahead is not another crossing
    await score(store,1,67000)
    assert len(await alerts(store))==2
    await score(store,2,66000)
    assert len(await alerts(store))==3  # retaking the record creates a new event
    notification = await (await store.conn.execute('SELECT COUNT(*) FROM web_notifications WHERE user_id=1')).fetchone()
    assert notification[0]==1  # one current weekly item, no inbox storm
    assert not await (await store.conn.execute("SELECT id FROM web_notifications WHERE user_id=2")).fetchone()


@pytest.mark.asyncio
async def test_other_track_previous_week_private_archived_and_first_score_do_not_notify(store):
    await score(store,1,70000,at=NOW-timedelta(days=7))
    await score(store,2,60000)
    assert await alerts(store)==[]
    await score(store,1,70000)
    # One is already behind, so this score cannot create a crossing.
    await score(store,2,61000)
    assert await alerts(store)==[]
    await store.conn.execute('UPDATE users SET archived_at=CURRENT_TIMESTAMP WHERE telegram_id=1')
    await store.conn.commit()
    await score(store,3,59000)
    assert len(await alerts(store))==1  # Two only
    await store.conn.execute('UPDATE reaction_leaderboard_profiles SET leaderboard_opt_in=0 WHERE telegram_id=2')
    await store.conn.commit()
    await score(store,3,58000)
    assert len(await alerts(store))==1
    other = weekly_period(NOW)[0]
    from app.race_rules import TRACKS
    other_id = next(key for key in TRACKS if key!=other['id'])
    await score(store,3,57000,track=other_id)
    assert len(await alerts(store))==1


@pytest.mark.asyncio
async def test_atomic_event_and_inbox_rollback_and_idempotence(store):
    async with store.transaction() as conn:
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0)")
    await score(store,1,70000)
    async with store.session() as conn:
        await conn.execute('BEGIN IMMEDIATE')
        cursor = await conn.execute('INSERT INTO race_game_scores(telegram_id,time_ms,created_at,track_id) VALUES(2,60000,?,?)',(NOW.isoformat(),weekly_period(NOW)[0]['id']))
        await service.record_overtakes(conn,cursor.lastrowid)
        await conn.rollback()
    assert await alerts(store)==[]
    assert (await (await store.conn.execute('SELECT COUNT(*) FROM web_notifications')).fetchone())[0]==0
    score_id = await score(store,2,60000)
    await service.record_overtakes(store.conn,score_id)
    await store.conn.commit()
    assert len(await alerts(store))==1
    status = await service.personal_weekly(1,now=NOW)
    assert status['place']==2 and status['alert_id'] and status['rival']['time_ms']==60000
    await score(store,1,59000)
    assert (await service.personal_weekly(1,now=NOW))['alert_id'] is None
    assert (await service.personal_weekly(1,now=NOW+timedelta(days=7))) is None


@pytest.mark.asyncio
async def test_delivery_is_deduplicated_coalesced_and_stale_alert_is_cancelled(store,monkeypatch):
    clock = Clock(NOW)
    monkeypatch.setattr(outbox,'time',clock)
    monkeypatch.setattr(service,'time',clock)
    await score(store,1,70000)
    await score(store,2,69000)
    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)))
    await service.dispatch_overtakes(bot,now=NOW)
    await service.dispatch_overtakes(bot,now=NOW)
    assert bot.send_message.await_count==1
    text = bot.send_message.await_args.kwargs['text']
    assert 'Two &lt;fast&gt;' in text and 'Попробуй перебить' in text
    button = bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
    assert '/race-game?' in button.web_app.url and 'weekly=1' in button.web_app.url
    await score(store,3,68000)
    clock.advance(seconds=30)
    await service.dispatch_overtakes(bot,now=NOW+timedelta(seconds=30))
    # One is cooling down; Two gets the actual crossing.
    assert bot.send_message.await_count==2
    await score(store,1,67000)
    clock.now = NOW+timedelta(hours=1)
    await service.dispatch_overtakes(bot,now=NOW+timedelta(hours=1))
    assert not any(call.kwargs['chat_id']==1 for call in bot.send_message.await_args_list[1:])


@pytest.mark.asyncio
async def test_actual_score_save_hook_requires_valid_telemetry(store,monkeypatch):
    module = importlib.import_module('app.db')
    track = weekly_period()[0]['id']
    slow,fast = replay(track,210),replay(track,220)
    assert await module.save_race_game_score(1,slow['time_ms'],slow['telemetry'],track_id=track)
    assert await module.save_race_game_score(2,fast['time_ms'],fast['telemetry'],track_id=track)
    assert len(await alerts(store))==1
    assert not await module.save_race_game_score(3,15000,[],track_id=track)
    assert len(await alerts(store))==1


@pytest.mark.asyncio
async def test_reclaimed_record_cancels_already_queued_message(store,monkeypatch):
    monkeypatch.setattr(outbox,'time',SimpleNamespace(time=lambda:NOW.timestamp()))
    monkeypatch.setattr(service,'time',SimpleNamespace(time=lambda:NOW.timestamp()))
    await score(store,1,70000)
    await score(store,2,69000)
    real_drain = outbox.drain
    monkeypatch.setattr(outbox,'drain',AsyncMock())
    await service.dispatch_overtakes(None,now=NOW)
    key = 'weekly-overtake:1'
    assert await outbox.delivery_counts(key)=={'pending':1}
    await score(store,1,68000)
    bot = SimpleNamespace(send_message=AsyncMock())
    await real_drain(bot,event_key=key)
    bot.send_message.assert_not_awaited()
    assert await outbox.delivery_counts(key)=={'cancelled':1}


@pytest.mark.parametrize('change',['tie','faster','private','archived','week-ended','score-deleted'])
async def test_pending_event_becomes_inactive(store,change):
    await score(store,1,70000)
    challenger = await score(store,2,69000)
    now = NOW.timestamp()
    if change in {'tie','faster'}:
        await score(store,1,69000 if change=='tie' else 68000)
    elif change=='private':
        await store.conn.execute('UPDATE reaction_leaderboard_profiles SET leaderboard_opt_in=0 WHERE telegram_id=1')
    elif change=='archived':
        await store.conn.execute('UPDATE users SET archived_at=CURRENT_TIMESTAMP WHERE telegram_id=1')
    elif change=='week-ended':
        now = weekly_period(NOW)[2].timestamp()
    elif change=='score-deleted':
        await store.conn.execute('DELETE FROM race_game_scores WHERE id=?',(challenger,))
    await store.conn.commit()
    assert await service.active_event(store.conn,1,now=now) is None


@pytest.mark.parametrize('seconds,expected',[pytest.param(3599.999,1,id='before-hour'),
    pytest.param(3600,2,id='at-hour'),pytest.param(3600.001,2,id='after-hour')])
async def test_overtake_cooldown_boundary(store,monkeypatch,seconds,expected):
    clock = Clock(NOW)
    monkeypatch.setattr(outbox,'time',clock)
    monkeypatch.setattr(service,'time',clock)
    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)))
    await score(store,1,70000)
    await score(store,2,69000)
    await service.dispatch_overtakes(bot,now=clock.now)
    await score(store,3,68000)
    clock.advance(seconds=seconds)
    await service.dispatch_overtakes(bot,now=clock.now)
    assert sum(call.kwargs['chat_id']==1 for call in bot.send_message.await_args_list) == expected


@pytest.mark.asyncio
async def test_personal_weekly_api_is_private_and_empty_account_is_explicit(api_client):
    response = await api_client.get('/api/engagement/weekly/me')
    assert response.status_code==200
    assert response.headers['cache-control']=='private, no-store'
    assert response.json()['user_id'] and response.json()['weekly'] is None
    from app.api.auth_api import require_hybrid_user_id
    from app.api.miniapp_api import web_app
    from fastapi import HTTPException
    def denied():
        raise HTTPException(401,'Not signed in')
    web_app.dependency_overrides[require_hybrid_user_id] = denied
    assert (await api_client.get('/api/engagement/weekly/me')).status_code==401
