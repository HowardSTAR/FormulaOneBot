"""Prediction results recover after downtime using durable queues and saved scores."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pandas as pd
import pytest
import pytest_asyncio

from app.services import prediction_notifications as n
from app.services.prediction_service import get_notification_state, mark_notification_state
from app.services.telegram_outbox import delivery_counts, drain, enqueue


@pytest_asyncio.fixture
async def prediction_delivery(db_session, monkeypatch):
    now = datetime.now(timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(n, 'datetime', FrozenDateTime)
    event = {'round': 17, 'event_name': 'Delivery GP',
             'race_start_utc': (now - timedelta(hours=4)).isoformat()}
    monkeypatch.setattr(n, 'get_season_schedule_short_async', AsyncMock(return_value=[event]))
    monkeypatch.setattr(n, 'get_users_with_settings', AsyncMock(return_value=[(12345, 'UTC')]))
    monkeypatch.setattr(n, 'mini_app_button', AsyncMock(return_value=None))
    codes = ['VER', 'NOR', 'PIA', 'LEC', 'HAM', 'RUS', 'ALO', 'SAI', 'STR', 'ANT']
    race = pd.DataFrame([{'Position': i + 1, 'Abbreviation': code,
                          'Points': 25 if i == 0 else 0, 'DataComplete': True}
                         for i, code in enumerate(codes)])
    monkeypatch.setattr(n, 'get_race_results_async', AsyncMock(return_value=race))
    qualifying = [dict(position=i, driver=code, name=f'Driver {code}') for i, code in enumerate(codes, 1)]
    monkeypatch.setattr(n, 'get_quali_for_round_async', AsyncMock(return_value=(17, qualifying)))
    monkeypatch.setattr(n, 'get_prediction_race_facts', AsyncMock(return_value={
        'fastest_lap_driver': 'HAM', 'first_retirement_driver': 'STR', 'safety_car': 0}))
    await db_session.conn.execute('INSERT INTO users(id,telegram_id) VALUES(1,12345)')
    await db_session.conn.execute("INSERT INTO prediction_profiles(user_id,display_name) VALUES(1,'Test Fan')")
    await db_session.conn.execute(
        '''INSERT INTO race_predictions(user_id,season,round,pole_driver,winner_driver,
           second_driver,third_driver,fourth_driver,fifth_driver,fastest_lap_driver,
           first_retirement_driver,safety_car)
           VALUES(1,?,17,'VER','VER','NOR','PIA','LEC','HAM','HAM','STR',0)''', (now.year,))
    await db_session.conn.execute('INSERT INTO web_notification_members VALUES(1,?)', (now.timestamp() - 60,))
    await db_session.conn.commit()
    await mark_notification_state(now.year, 17, 'opened_sent')
    await mark_notification_state(now.year, 17, 'closing_sent')
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 42
    return db_session, now, event, bot


async def saved_score(database, season, *, complete=True):
    await database.conn.execute(
        '''INSERT INTO prediction_round_results(season,round,event_name,pole_driver,winner_driver,
           second_driver,third_driver,fourth_driver,fifth_driver,fastest_lap_driver,
           first_retirement_driver,safety_car,max_points)
           VALUES(?,17,'Delivery GP','VER','VER','NOR','PIA','LEC','HAM',?,'STR',0,37)''',
        (season, 'HAM' if complete else None))
    # A historic total must not be replaced by today's scoring rules or API data.
    await database.conn.execute(
        'UPDATE race_predictions SET points=17,max_points=37,breakdown_json=?', ('[]',))
    await database.conn.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize('age', [timedelta(hours=4), timedelta(days=7)])
async def test_recent_results_send_after_restart_once_in_both_channels(prediction_delivery, age):
    database, now, event, bot = prediction_delivery
    event['race_start_utc'] = (now - age).isoformat()
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now - timedelta(minutes=1))
    bot.send_message.assert_awaited_once()
    assert 'Итоги прогнозов' in bot.send_message.await_args.kwargs['text']
    assert 'Test Fan' in bot.send_message.await_args.kwargs['text']
    assert (await get_notification_state(now.year, 17))['results_sent']
    assert await delivery_counts(f'prediction:results:{now.year}:17') == {'sent': 1}
    assert (await (await database.conn.execute('SELECT COUNT(*) FROM web_notifications')).fetchone())[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy_sent', [False, True])
@pytest.mark.parametrize('complete', [False, True])
async def test_saved_results_recover_without_api_or_rescoring(prediction_delivery, monkeypatch, legacy_sent, complete):
    database, now, _, bot = prediction_delivery
    await saved_score(database, now.year, complete=complete)
    if legacy_sent:
        await mark_notification_state(now.year, 17, 'results_sent')
    score = AsyncMock(side_effect=AssertionError('Saved totals must be preserved'))
    monkeypatch.setattr(n, 'score_prediction_round', score)
    await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_awaited_once()
    text = bot.send_message.await_args.kwargs['text']
    assert '17/37' in text
    assert ('Предварительные итоги' in text) is (not complete)
    n.get_race_results_async.assert_not_awaited()
    n.get_prediction_race_facts.assert_not_awaited()
    score.assert_not_awaited()
    row = await (await database.conn.execute('SELECT points,max_points,breakdown_json FROM race_predictions')).fetchone()
    assert tuple(row) == (17, 37, '[]')


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['results', 'results-updated', 'results-manual'])
@pytest.mark.parametrize('legacy_sent', [False, True])
async def test_existing_queue_resumes_without_duplicate_broadcast(prediction_delivery, kind, legacy_sent):
    database, now, _, bot = prediction_delivery
    key = f'prediction:{kind}:{now.year}:17' + (':fingerprint' if kind == 'results-manual' else '')
    await enqueue(key, 'Saved broadcast', None, [(12345, 'UTC')], (now + timedelta(days=1)).timestamp())
    if legacy_sent:
        await mark_notification_state(now.year, 17, 'results_sent')
    await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_not_awaited()
    n.get_race_results_async.assert_not_awaited()
    assert (await get_notification_state(now.year, 17))['results_sent']
    await drain(bot)
    bot.send_message.assert_awaited_once()
    assert bot.send_message.await_args.kwargs['text'] == 'Saved broadcast'
    assert (await (await database.conn.execute('SELECT COUNT(*) FROM telegram_delivery_batches')).fetchone())[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy_sent', [False, True])
async def test_old_results_do_not_broadcast_after_restart(prediction_delivery, legacy_sent):
    database, now, event, bot = prediction_delivery
    event['race_start_utc'] = (now - timedelta(days=7, seconds=1)).isoformat()
    await saved_score(database, now.year)
    if legacy_sent:
        await mark_notification_state(now.year, 17, 'results_sent')
    await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_not_awaited()
    assert (await get_notification_state(now.year, 17))['results_sent']
    assert await delivery_counts(f'prediction:results:{now.year}:17') == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_data', ['missing', 'live', 'zero-points'])
async def test_results_wait_for_complete_classification_then_retry(prediction_delivery, bad_data):
    _, now, _, bot = prediction_delivery
    original = n.get_race_results_async.return_value
    incomplete = original.copy()
    if bad_data == 'live':
        incomplete['DataComplete'] = False
    elif bad_data == 'zero-points':
        incomplete['Points'] = 0
    else:
        incomplete = None
    n.get_race_results_async.return_value = incomplete
    await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_not_awaited()
    assert not (await get_notification_state(now.year, 17))['results_sent']
    n.get_race_results_async.return_value = original
    await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("issue", ["missing_p1", "bad_tail", "duplicate_position", "duplicate_code", "quali_p2",
                                   "duplicate_pole", "wrong_round", "unknown_round"])
async def test_bad_positions_do_not_settle_or_publish_before_retry(prediction_delivery, issue, monkeypatch):
    database, now, _, bot = prediction_delivery
    valid = n.get_race_results_async.return_value
    invalid = valid.copy()
    qualifying = n.get_quali_for_round_async.return_value
    if issue == "missing_p1":
        invalid["Position"] += 1
    elif issue == "bad_tail":
        invalid.loc[9, "Position"] = 11
    elif issue == "duplicate_position":
        invalid.loc[1, "Position"] = 1
    elif issue == "duplicate_code":
        invalid.loc[2, "Abbreviation"] = "ver"
    elif issue == "quali_p2":
        n.get_quali_for_round_async.return_value = (17, [{"position": 2, "driver": "NOR"}])
    elif issue in {"wrong_round", "unknown_round"}:
        n.get_quali_for_round_async.return_value = (16 if issue == "wrong_round" else None, qualifying[1])
    else:
        n.get_quali_for_round_async.return_value = (17, [{"position": 1, "driver": code} for code in ("NOR", "VER")])
    n.get_race_results_async.return_value = invalid
    score = AsyncMock(wraps=n.score_prediction_round)
    monkeypatch.setattr(n, "score_prediction_round", score)
    await n.check_and_notify_predictions(bot, not_before=now)
    score.assert_not_awaited()
    n.get_prediction_race_facts.assert_not_awaited()
    bot.send_message.assert_not_awaited()
    assert not (await get_notification_state(now.year, 17))["results_sent"]
    assert (await (await database.conn.execute("SELECT points FROM race_predictions")).fetchone())["points"] is None
    assert not await (await database.conn.execute("SELECT 1 FROM prediction_round_results")).fetchone()
    n.get_race_results_async.return_value = valid
    n.get_quali_for_round_async.return_value = qualifying
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now)
    score.assert_awaited_once()
    bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_enqueue_failure_retries_saved_score_after_restart(prediction_delivery, monkeypatch):
    _, now, _, bot = prediction_delivery
    original = n.enqueue
    monkeypatch.setattr(n, 'enqueue', AsyncMock(side_effect=RuntimeError('Queue unavailable')))
    with pytest.raises(RuntimeError, match='Queue unavailable'):
        await n.check_and_notify_predictions(bot, not_before=now)
    assert not (await get_notification_state(now.year, 17))['results_sent']
    bot.send_message.assert_not_awaited()
    monkeypatch.setattr(n, 'enqueue', original)
    await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_awaited_once()
    n.get_race_results_async.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('remaining,expect_open', [(4, True), (1, False)])
async def test_restart_invites_only_while_open_and_before_closing_reminder(prediction_delivery, monkeypatch, remaining, expect_open):
    database, now, event, bot = prediction_delivery
    event['race_start_utc'] = (now + timedelta(days=1)).isoformat()
    await database.conn.execute("UPDATE prediction_notification_state SET opened_sent=0, closing_sent=0")
    await database.conn.commit()
    monkeypatch.setattr(n, 'get_prediction_window', lambda e: (now - timedelta(hours=1), now + timedelta(hours=remaining)))
    opened = AsyncMock(return_value=1)
    monkeypatch.setattr(n, '_send_prediction_opened', opened)
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now)
    assert opened.await_count == int(expect_open)


@pytest.mark.asyncio
@pytest.mark.sqlite
async def test_state_writer_survives_shared_stale_wal_snapshot(prediction_delivery):
    import aiosqlite
    database, now, _, _ = prediction_delivery
    await database.conn.execute('BEGIN')
    await (await database.conn.execute('SELECT COUNT(*) FROM prediction_notification_state')).fetchone()
    async with aiosqlite.connect(database.db_path) as other:
        await other.execute('UPDATE prediction_notification_state SET closing_sent=0')
        await other.commit()
    # Upgrading database.conn here would raise SQLITE_BUSY_SNAPSHOT indefinitely.
    await mark_notification_state(now.year, 17, 'results_sent')
    await database.conn.rollback()
    assert (await get_notification_state(now.year, 17))['results_sent']


@pytest.mark.asyncio
@pytest.mark.sqlite
async def test_scoring_survives_shared_stale_wal_snapshot(prediction_delivery):
    import aiosqlite
    from app.services.prediction_service import score_prediction_round
    database, now, _, _ = prediction_delivery
    await database.conn.execute('BEGIN')
    await (await database.conn.execute('SELECT COUNT(*) FROM race_predictions')).fetchone()
    async with aiosqlite.connect(database.db_path) as other:
        await other.execute("UPDATE race_predictions SET winner_driver='NOR'")
        await other.commit()
    await score_prediction_round(now.year, 17, 'Delivery GP', {'winner_driver': 'NOR'})
    await database.conn.rollback()
    row = await (await database.conn.execute('SELECT points FROM race_predictions')).fetchone()
    assert row['points'] > 0


@pytest.mark.asyncio
async def test_incomplete_sprint_does_not_settle_predictions_after_restart(prediction_delivery, monkeypatch):
    database, now, event, bot = prediction_delivery
    event['sprint_start_utc'] = (now - timedelta(days=1)).isoformat()
    valid = n.get_race_results_async.return_value.copy()
    live = valid.copy()
    live['DataComplete'] = False
    monkeypatch.setattr(n, 'get_sprint_results_async', AsyncMock(side_effect=[live, valid]))
    await n.check_and_notify_predictions(bot, not_before=now)
    assert not await (await database.conn.execute("SELECT 1 FROM prediction_round_results")).fetchone()
    bot.send_message.assert_not_awaited()
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_awaited_once()
    assert n.get_sprint_results_async.await_count == 2


@pytest.mark.parametrize('status', ['suspended', 'red_flag', 'live', 'postponed', 'cancelled', 'unknown'])
async def test_unfinished_race_blocks_scoring_even_with_full_table(prediction_delivery, status):
    database, now, event, bot = prediction_delivery
    event['race_status'] = status
    await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_not_awaited()
    n.get_prediction_race_facts.assert_not_awaited()
    assert not await (await database.conn.execute("SELECT 1 FROM prediction_round_results")).fetchone()
    assert not await (await database.conn.execute("SELECT 1 FROM web_notifications")).fetchone()
    event['race_status'] = 'finished'
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_awaited_once()


@pytest.mark.parametrize('sprint', [False, True])
@pytest.mark.parametrize('issue', ['incomplete', 'short', 'bad_tail', 'identity', 'live'])
async def test_pole_requires_publishable_qualifying_results(prediction_delivery, monkeypatch, sprint, issue):
    database, now, event, bot = prediction_delivery
    kind = 'sprint_quali' if sprint else 'quali'
    status_key = 'sprint_qualifying_status' if sprint else 'qualifying_status'
    event[kind + '_start_utc'] = (now - timedelta(days=1)).isoformat()
    valid = n.get_quali_for_round_async.return_value[1]
    rows = [dict(row) for row in valid]
    if issue == 'incomplete':
        rows[-1]['DataComplete'] = False
    elif issue == 'short':
        del rows[1:]
    elif issue == 'bad_tail':
        rows[-1]['position'] = 11
    elif issue == 'identity':
        rows[-1]['name'] = '?'
    else:
        event[status_key] = 'live'
    if sprint:
        monkeypatch.setattr(n, 'get_sprint_quali_results_async', AsyncMock(return_value=rows))
    else:
        n.get_quali_for_round_async.return_value = (17, rows)
    await n.check_and_notify_predictions(bot)
    bot.send_message.assert_not_awaited()
    n.get_prediction_race_facts.assert_not_awaited()
    assert not await (await database.conn.execute("SELECT 1 FROM prediction_round_results")).fetchone()
    assert (await (await database.conn.execute("SELECT points FROM race_predictions")).fetchone())[0] is None
    event[status_key] = 'finished'
    rows[:] = valid
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now)
    bot.send_message.assert_awaited_once()


@pytest.mark.parametrize("telegram", [True, False])
async def test_prediction_web_retry_recovers_push_without_replaying_or_rescoring(prediction_delivery, monkeypatch, telegram):
    from app.services import web_notifications as web

    database, now, _, bot = prediction_delivery
    if not telegram:
        n.get_users_with_settings.return_value = []
    async with database.transaction() as conn:
        await conn.execute("INSERT INTO users(id,telegram_id,notification_channel,language) VALUES(2,23456,'web','en')")
        await conn.execute("INSERT INTO web_notification_members VALUES(2,0)")
        await conn.execute("""INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at)
                              VALUES(2,'https://push.test','{}',0)""")
        await conn.execute("""INSERT INTO race_predictions(user_id,season,round,pole_driver,winner_driver,
                              second_driver,third_driver,fourth_driver,fifth_driver,fastest_lap_driver,
                              first_retirement_driver,safety_car)
                              VALUES(2,?,17,'NOR','VER','NOR','PIA','LEC','HAM','HAM','STR',0)""", (now.year,))
    score = AsyncMock(wraps=n.score_prediction_round)
    monkeypatch.setattr(n, 'score_prediction_round', score)
    with monkeypatch.context() as failed:
        failed.setattr(web, 'publish', AsyncMock(side_effect=RuntimeError('outage')))
        await n.check_and_notify_predictions(bot)
    assert bot.send_message.await_count == int(telegram)
    assert not (await get_notification_state(now.year, 17))['results_sent']
    assert not await (await database.conn.execute("SELECT 1 FROM web_notifications")).fetchone()
    for _ in range(2):
        await n.check_and_notify_predictions(bot, not_before=now)
    score.assert_awaited_once()
    n.get_race_results_async.assert_awaited_once()
    assert bot.send_message.await_count == int(telegram)
    assert (await get_notification_state(now.year, 17))['results_sent']
    assert (await (await database.conn.execute("SELECT count(*) FROM web_notifications")).fetchone())[0] == 2
    english = await (await database.conn.execute("SELECT title,body FROM web_notifications WHERE user_id=2")).fetchone()
    assert english['title'] == 'Prediction results' and 'Test Fan' in english['body']
    assert (await (await database.conn.execute("SELECT count(*) FROM web_push_outbox")).fetchone())[0] == 1
