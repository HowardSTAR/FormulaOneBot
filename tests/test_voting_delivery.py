from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from contextlib import ExitStack

import pytest

from app.utils.voting_window import voting_closes_at


def test_voting_deadline_is_identical_with_or_without_start_time():
    expected = datetime(2026, 9, 8, 21, tzinfo=timezone.utc)
    assert voting_closes_at({"date": "2026-09-06"}) == expected
    assert voting_closes_at({"race_start_utc": "2026-09-06T13:00:00Z"}) == expected
    assert voting_closes_at({}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("downtime", [timedelta(0), timedelta(hours=4)])
async def test_voting_delivers_at_deadline_to_groups_and_retries_without_duplicates(db_session, downtime):
    from app.utils.notifications import check_and_notify_voting_results
    deadline = datetime(2026, 9, 8, 21, tzinfo=timezone.utc)
    event = {"round": 16, "date": "2026-09-06", "event_name": "Test & GP"}
    receipts = set()
    async def seen(*key):
        return key in receipts
    async def record(*key):
        receipts.add(key)
    send = AsyncMock(side_effect=[True, False, True])
    last = AsyncMock(return_value=None)
    with ExitStack() as stack:
        prefix = "app.utils.notifications."
        for name, value in {
            "get_season_schedule_short_async": [event],
            "get_users_with_settings": [(42, "Europe/Moscow")],
            "get_all_group_chats": [-100123, -100123],
            "get_race_avg_for_round": (4.5, 12),
            "get_driver_vote_winner": ("NOR", 7),
            "get_driver_full_name_async": "Lando Norris",
        }.items():
            stack.enter_context(patch(prefix + name, AsyncMock(return_value=value)))
        stack.enter_context(patch(prefix + "get_last_notified_voting_round", last))
        mark_round = stack.enter_context(patch(prefix + "set_last_notified_voting_round", AsyncMock()))
        stack.enter_context(patch(prefix + "was_reminder_sent", side_effect=seen))
        stack.enter_context(patch(prefix + "set_reminder_sent", side_effect=record))
        stack.enter_context(patch(prefix + "safe_send_message", send))
        clock = stack.enter_context(patch(prefix + "datetime", wraps=datetime))
        clock.now.return_value = deadline - timedelta(seconds=1)
        await check_and_notify_voting_results(object(), not_before=deadline - timedelta(days=1))
        send.assert_not_awaited()
        clock.now.return_value = deadline + downtime
        started = deadline + downtime - timedelta(seconds=1)
        await check_and_notify_voting_results(object(), not_before=started)
        mark_round.assert_not_awaited()
        await check_and_notify_voting_results(object(), not_before=started)
        mark_round.assert_awaited_once_with(2026, 16)
    assert [call.args[1] for call in send.await_args_list] == [42, -100123, -100123]
    assert "4.5" in send.await_args.args[2]
    assert "Lando Norris" in send.await_args.args[2]
    assert "Test &amp; GP" in send.await_args.args[2]


@pytest.mark.asyncio
async def test_old_group_voting_is_skipped_even_without_private_recipients():
    from app.utils.notifications import check_and_notify_voting_results
    now = datetime.now(timezone.utc)
    with ExitStack() as stack:
        prefix = "app.utils.notifications."
        for name, value in {
            "get_season_schedule_short_async": [{"round": 1, "date": "2020-01-05"}],
            "get_users_with_settings": [],
            "get_all_group_chats": [-100123],
            "get_last_notified_voting_round": None,
        }.items():
            stack.enter_context(patch(prefix + name, AsyncMock(return_value=value)))
        mark = stack.enter_context(patch(prefix + "set_last_notified_voting_round", AsyncMock()))
        send = stack.enter_context(patch(prefix + "safe_send_message", AsyncMock()))
        await check_and_notify_voting_results(object(), not_before=now)
    mark.assert_awaited_once_with(now.year, 1)
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_driver_vote_api_rejects_after_shared_deadline(api_client):
    with patch("app.api.miniapp_api.get_season_schedule_short_async",
               AsyncMock(return_value=[{"round": 1, "date": "2020-01-05"}])):
        response = await api_client.post("/api/votes/driver", json={
            "season": 2020, "round": 1, "driver_code": "NOR",
        })
    assert response.status_code == 400



@pytest.mark.asyncio
async def test_restart_recovers_false_voting_watermark_once_for_web_only(db_session, monkeypatch):
    from app.utils import notifications as n

    event = {"round": 16, "date": "2026-09-06", "event_name": "Test GP"}
    now = voting_closes_at(event) + timedelta(hours=2)
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO users(id,email) VALUES(1,'fan@example.test')")
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0)")
    await n.set_last_notified_voting_round(2026, 16)
    monkeypatch.setattr(n, 'get_season_schedule_short_async', AsyncMock(return_value=[event]))
    monkeypatch.setattr(n, 'get_race_avg_for_round', AsyncMock(return_value=(4.5, 2)))
    monkeypatch.setattr(n, 'get_driver_vote_winner', AsyncMock(return_value=(None, 0)))
    with patch.object(n, 'datetime', wraps=datetime) as clock:
        clock.now.return_value = now
        for _ in range(2):
            await n.check_and_notify_voting_results(object(), not_before=now)
    n.get_race_avg_for_round.assert_awaited_once()
    assert await n._result_delivery_started('voting_results', 2026, 16)
    assert (await (await db_session.conn.execute(
        "SELECT COUNT(*) FROM web_notifications WHERE event_key='voting-results:2026:16'"
    )).fetchone())[0] == 1


@pytest.mark.asyncio
async def test_separate_invite_after_results_respects_topics_votes_and_expiry(db_session, monkeypatch):
    from types import SimpleNamespace
    import pandas as pd
    from app.services import telegram_outbox as outbox
    from app.utils import notifications as n

    start = datetime(2026, 9, 6, 13, tzinfo=timezone.utc)
    published = start + timedelta(hours=2, minutes=7)
    now = published + timedelta(minutes=59, seconds=59)
    event = {'round': 16, 'date': '2026-09-06', 'event_name': 'Test & GP', 'race_start_utc': start.isoformat()}
    frame = pd.DataFrame([dict(Position=i, Abbreviation=code, Points=26-i, DataComplete=True)
                          for i, code in enumerate('ANT VER NOR HAM ALO LEC HAD GAS PIA SAI'.split(), 1)])
    monkeypatch.setattr(n, 'datetime', SimpleNamespace(now=lambda tz: now, fromtimestamp=datetime.fromtimestamp))
    monkeypatch.setattr(n, 'get_season_schedule_short_async', AsyncMock(return_value=[event]))
    monkeypatch.setattr(n, 'get_race_results_async', AsyncMock(return_value=frame))
    monkeypatch.setattr(outbox, 'time', SimpleNamespace(time=lambda: now.timestamp()))
    monkeypatch.setenv('MINI_APP_URL', 'https://example.test')
    async with db_session.transaction() as conn:
        await conn.execute("""INSERT INTO users(id,telegram_id,language,notification_channel,notification_topics)
            VALUES(1,111,'ru','telegram',4),(2,222,'en','telegram',4),(3,333,'ru','telegram',1),
                  (4,444,'en','web',4),(5,555,'ru','inbox',4),(6,666,'ru','telegram',4)""")
        await conn.execute("INSERT INTO web_notification_members SELECT id,0 FROM users")
        await conn.execute("INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at) VALUES(4,'https://push.test','{}',0)")
        await conn.execute("INSERT INTO race_votes(user_id,season,round,rating) VALUES(1,2026,16,5)")
        await conn.execute("INSERT INTO web_notification_events VALUES('2026:16:race-results',?)", (published.timestamp(),))
    key = 'voting-invite:2026:16'
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 123
    await n.check_and_notify_voting_invite(bot)
    assert not await outbox.delivery_counts(key)
    now += timedelta(seconds=1)
    frame.loc[0, 'DataComplete'] = False
    await n.check_and_notify_voting_invite(bot)
    assert not await outbox.delivery_counts(key)
    frame.loc[0, 'DataComplete'] = True
    for _ in range(2):
        await n.check_and_notify_voting_invite(bot)
    async with db_session.transaction() as conn:
        batch = await (await conn.execute('SELECT expires FROM telegram_delivery_batches WHERE event_key=?', (key,))).fetchone()
        assert batch[0] == voting_closes_at(event).timestamp()
        items = await (await conn.execute('SELECT user_id,title,url FROM web_notifications ORDER BY user_id')).fetchall()
        assert [r['user_id'] for r in items] == [2, 4, 5, 6]
        assert items[1]['title'] == 'Voting is open' and items[1]['url'] == '/voting?season=2026&round=16'
        assert (await (await conn.execute("SELECT COUNT(*) FROM web_push_outbox")).fetchone())[0] == 1
        await conn.execute("INSERT INTO driver_votes(user_id,season,round,driver_code) VALUES(6,2026,16,'VER')")
    await outbox.drain(bot, event_key=key)
    bot.send_message.assert_awaited_once()
    sent = bot.send_message.await_args.kwargs
    assert sent['chat_id'] == 222 and 'Voting is open' in sent['text'] and 'Test &amp; GP' in sent['text']
    assert sent['reply_markup'].inline_keyboard[0][0].web_app.url.endswith('/voting?season=2026&round=16')
    assert await n.get_last_notified_voting_invite_round(2026) == 16


@pytest.mark.asyncio
async def test_voting_only_audience_recovers_web_write_without_second_telegram(db_session, monkeypatch):
    from types import SimpleNamespace
    import pandas as pd
    from app.services import telegram_outbox as outbox, web_notifications as web
    from app.utils import notifications as n

    start = datetime(2026, 9, 6, 13, tzinfo=timezone.utc)
    now = start + timedelta(hours=3)
    event = {'round': 16, 'race_start_utc': start.isoformat(), 'event_name': 'Test'}
    frame = pd.DataFrame([dict(Position=i, Abbreviation=code, Points=26-i, DataComplete=True)
                          for i, code in enumerate('ANT VER NOR HAM ALO LEC HAD GAS PIA SAI'.split(), 1)])
    monkeypatch.setattr(n, 'datetime', SimpleNamespace(now=lambda tz: now))
    monkeypatch.setattr(n, 'get_season_schedule_short_async', AsyncMock(return_value=[event]))
    monkeypatch.setattr(n, 'get_race_results_async', AsyncMock(return_value=frame))
    monkeypatch.setattr(outbox, 'time', SimpleNamespace(time=lambda: now.timestamp()))
    monkeypatch.setenv('MINI_APP_URL', 'https://example.test')
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO users(id,telegram_id,notification_topics) VALUES(1,111,4)")
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0)")
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 7
    await n.check_and_notify_voting_invite(bot)
    key = 'voting-invite:2026:16'
    assert not await outbox.delivery_counts(key)
    await n.set_last_notified_round(2026, 16)
    with patch.object(web, 'publish', side_effect=RuntimeError('web unavailable')):
        await n.check_and_notify_voting_invite(bot)
    await outbox.drain(bot, event_key=key)
    assert await n.get_last_notified_voting_invite_round(2026) is None
    await n.check_and_notify_voting_invite(bot)
    await outbox.drain(bot, event_key=key)
    assert await n.get_last_notified_voting_invite_round(2026) == 16
    assert (await (await db_session.conn.execute('SELECT COUNT(*) FROM web_notifications')).fetchone())[0] == 1
    bot.send_message.assert_awaited_once()
