from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
import pytest
from tests.support import Clock


@pytest.mark.asyncio
@pytest.mark.parametrize('offset,restarted,already,expected', [
    pytest.param(120+1/60,False,False,False,id='one-second-before-window'),
    pytest.param(120,False,False,True,id='window-opens'),
    pytest.param(115+1/60,False,False,True,id='one-second-before-window-end'),
    pytest.param(115,False,False,False,id='window-end'),
    pytest.param(0,False,False,False,id='deadline'),
    pytest.param(119,True,False,True,id='restart-during-window'),
    pytest.param(114,True,False,False,id='restart-after-window'),
    pytest.param(120,False,True,False,id='already-sent'),
])
async def test_closing_window(monkeypatch, offset, restarted, already, expected):
    from app.services import prediction_notifications as n
    now = Clock().now
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls,tz=None):
            return now if tz else now.replace(tzinfo=None)
    monkeypatch.setattr(n,'datetime',FrozenDateTime)
    monkeypatch.setattr(n, 'get_season_schedule_short_async', AsyncMock(return_value=[{'round':1}]))
    monkeypatch.setattr(n, 'get_users_with_settings', AsyncMock(return_value=[(1,'UTC')]))
    monkeypatch.setattr(n, 'get_notification_state', AsyncMock(return_value={'opened_sent':True,'results_sent':True,'closing_sent':already}))
    monkeypatch.setattr(n, 'get_prediction_window', lambda e: (now-timedelta(days=1),now+timedelta(minutes=offset)))
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(n, '_send_prediction_closing', send)
    monkeypatch.setattr(n, 'mark_notification_state', AsyncMock())
    await n.check_and_notify_predictions(AsyncMock(), not_before=now-timedelta(seconds=1) if restarted else None)
    assert bool(send.await_count) is expected


@pytest.mark.asyncio
async def test_closing_queues_only_recipients_without_legacy_receipts(monkeypatch):
    from app.services import prediction_notifications as n
    receipts = {1}
    async def seen(tg, *args): return tg in receipts
    monkeypatch.setattr(n, 'was_reminder_sent', seen)
    monkeypatch.setattr(n, 'publish_web', AsyncMock())
    monkeypatch.setattr(n, 'mini_app_button', AsyncMock(return_value=None))
    sender = AsyncMock()
    monkeypatch.setattr(n, '_queue_prediction', sender)
    args = (AsyncMock(), {'season':2026,'round':1,'event_name':'Test GP'}, [(1,'UTC'),(2,'UTC')])
    assert await n._send_prediction_closing(*args)
    assert sender.call_args.args[-1] == [(2,'UTC')]


@pytest.mark.asyncio
async def test_sprint_and_gp_have_separate_deadlines_receipts_and_expiry(db_session, monkeypatch):
    from app.services import prediction_notifications as n, telegram_outbox as outbox
    from app.services.prediction_service import get_notification_state
    from types import SimpleNamespace
    now = datetime(2026, 9, 4, 12, tzinfo=timezone.utc)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(n, 'datetime', Frozen)
    monkeypatch.setattr(outbox, 'time', SimpleNamespace(time=lambda: now.timestamp()))
    sprint = now + timedelta(hours=2)
    quali = sprint + timedelta(days=1)
    event = {'round': 16, 'event_name': 'Test',
             'practice1_start_utc': (now-timedelta(hours=2)).isoformat(),
             'sprint_quali_start_utc': sprint.isoformat(), 'quali_start_utc': quali.isoformat()}
    monkeypatch.setattr(n, 'get_season_schedule_short_async', AsyncMock(return_value=[event]))
    monkeypatch.setattr(n, 'mini_app_button', AsyncMock(return_value=None))
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO users(id,telegram_id,notify_before) VALUES(1,111,60),(2,222,120)")
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0),(2,0)")
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 14
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now)
    assert not (await get_notification_state(2026, 16))['closing_sent']
    assert bot.send_message.await_count == 1
    assert 'спринт' in bot.send_message.await_args.kwargs['text'].lower()
    async with db_session.transaction() as conn:
        rows = await (await conn.execute('SELECT user_id,event_key,body FROM web_notifications ORDER BY user_id')).fetchall()
        assert [r['event_key'] for r in rows] == ['prediction-closing:2026:16:sprint', 'reminder:2026:16:sprint_quali:120']
        assert 'прогноз' in rows[1]['body'].lower() and 'спринт' in rows[1]['body'].lower().split('прогноз')[-1]
    now += timedelta(days=1)
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now)
    assert (await get_notification_state(2026, 16))['closing_sent']
    assert bot.send_message.await_count == 2
    rows = await (await db_session.conn.execute(
        "SELECT event_key,expires FROM telegram_delivery_batches WHERE event_key LIKE 'prediction:closing:%'")).fetchall()
    assert dict(rows) == {'prediction:closing:2026:16:sprint': sprint.timestamp(), 'prediction:closing:2026:16': quali.timestamp()}


def test_sprint_warnings_follow_each_2027_sprint_qualifying_deadline():
    from app.services.published_calendar import official, races
    from app.services.prediction_service import sprint_prediction_deadline
    from app.services.session_alerts import forecast_kind

    weekends = races(official(2027))
    assert sum(sprint_prediction_deadline(e) is not None for e in weekends) == 10
    for event in weekends:
        if not event['is_sprint_weekend']:
            assert sprint_prediction_deadline(event) is None
            continue
        sq = datetime.fromisoformat(event['sprint_quali_start_utc'])
        assert sprint_prediction_deadline(event) == sq
        assert forecast_kind(event, sq, 'sprint_quali', 120)
        assert not forecast_kind(event, sq, 'sprint_quali', 60)
        assert forecast_kind(event, datetime.fromisoformat(event['quali_start_utc']), 'quali', 120)
        for key in ('sprint_status', 'sprint_qualifying_status'):
            assert sprint_prediction_deadline({**event, key: 'cancelled'}) is None


@pytest.mark.parametrize("lead,action", [(240, "open"), (120, "closing")])
async def test_latest_revision_delivers_once_after_two_qualifying_moves(db_session, monkeypatch, lead, action):
    from app.services import prediction_notifications as n, telegram_outbox as outbox
    from app.services.schedule_changes import current_delivery, observe

    now = datetime.now(timezone.utc)
    year = now.year
    event = {'season': year, 'round': 16, 'event_name': 'Test',
             'practice1_start_utc': (now-timedelta(hours=2)).isoformat()}
    start = now + timedelta(minutes=lead)
    for delta in (60, 30):
        event['quali_start_utc'] = (start-timedelta(minutes=delta)).isoformat()
        await observe(year, [event], now-timedelta(minutes=delta))
    event['quali_start_utc'] = start.isoformat()
    monkeypatch.setattr(n, 'get_season_schedule_short_async', AsyncMock(return_value=[event]))
    monkeypatch.setattr(n, 'mini_app_button', AsyncMock(return_value=None))
    monkeypatch.setattr('app.services.championship.enrich_event', AsyncMock(return_value=event))
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO users(id,telegram_id,notify_before) VALUES(1,111,60)")
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0)")
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 14
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_awaited_once()
    assert await outbox.delivery_counts(f'prediction:{action}:{year}:16:v2') == {'sent': 1}
    rows = await (await db_session.conn.execute("SELECT event_key FROM web_notifications")).fetchall()
    assert [row[0] for row in rows] == [f'prediction-{action}:{year}:16:v2']
    assert await current_delivery(db_session.conn, rows[0][0], start.timestamp())
