"""Post-race recovery and presentation with isolated data and no external sends."""
import io
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from app.services.race_report import favorites_text
from app.utils import notifications as n
from app.utils.localized_text import BOT_LANGUAGE, bot_locale, bot_text


def classification():
    return pd.DataFrame([dict(Position=i + 1, Abbreviation=code, FirstName='Test', LastName=code,
                              FullName=f'Test {code}', TeamName='Red Bull' if i < 2 else 'Other',
                              Points=25 if i == 0 else 18 if i == 1 else 0, DataComplete=True)
                         for i, code in enumerate(['VER', 'HAD', 'NOR', 'PIA', 'LEC', 'HAM', 'RUS', 'ANT', 'ALO', 'SAI'])])


@pytest.fixture
def report(monkeypatch):
    event = dict(round=17, event_name='Test GP', race_status='finished',
                 race_start_utc=(datetime.now(timezone.utc) - timedelta(hours=3)).isoformat())
    drivers = pd.DataFrame([dict(driverCode='VER', points=301)])
    teams = pd.DataFrame([dict(constructorName='Red Bull Racing', points=411)])
    for name, value in {
        'get_season_schedule_short_async': [event], 'get_race_results_async': classification(),
        'get_driver_standings_async': drivers, 'get_constructor_standings_async': teams,
        'get_users_with_settings': [(111, 'UTC', 60, 1, 0, 0), (222, 'UTC', 60, 1, 0, 0)],
        'get_users_favorites_for_notifications': {111: {'drivers': ['VER'], 'teams': ['Red Bull']}},
        'get_all_group_chats': [],
        'web_classification': True, 'publish_web': True, 'mini_app_button': None,
    }.items():
        monkeypatch.setattr(n, name, AsyncMock(return_value=value))
    monkeypatch.setattr(n, 'create_f1_style_classification_image', lambda **kwargs: io.BytesIO(b'png-test'))
    return event


def test_favorites_distinguish_race_points_from_total_and_unknown():
    rows = [{'pos': 1, 'driver_code': 'VER', 'team': 'Red Bull', 'points': 12.5},
            {'pos': 2, 'driver_code': 'HAD', 'team': 'Red Bull', 'points': 9}]
    favorites = {'drivers': ['ver', 'VER'], 'teams': ['Red Bull']}
    drivers = pd.DataFrame([{'driverCode': 'VER', 'points': 201.5}])
    teams = pd.DataFrame([{'constructorName': 'Red Bull Racing', 'points': 303}])
    text = favorites_text(rows, favorites, drivers, teams, round_num=17)
    assert text.count('VER:') == 1 and '+12.5 очк. за гонку; всего 201.5 очк.' in text
    assert 'Red Bull: +21.5 очк. за гонку; всего 303 очк.' in text
    drivers.attrs['round'] = teams.attrs['round'] = 16
    pending = favorites_text(rows, favorites, drivers, teams, round_num=17)
    assert 'уточняется' in pending and '201.5' not in pending and '303' not in pending


@pytest.mark.asyncio
async def test_late_recap_edits_the_original_card_for_opted_in_users(db_session, report, monkeypatch):
    monkeypatch.setenv('TELEGRAM_RICH_MESSAGES', '1')
    n.get_users_with_settings.return_value = [
        (111, 'UTC', 60, 1, 0, True, 0, 'ru', True), (222, 'UTC', 60, 1, 31, False, 0, 'ru', False),
    ]
    n.get_all_group_chats.return_value = [-999]
    ready = {'status': 'ready', 'items': [{'title': 'Winner', 'text': 'Verified result'}],
             'commentary': {'status': 'ready'}, 'chronicle': [{'title': 'Круг 8: красный флаг.'}]}
    load = AsyncMock(return_value={'status': 'partial', 'items': [], 'commentary': {'status': 'waiting'}})
    monkeypatch.setattr(n, 'get_race_recap', load)
    await n.check_and_send_results(None)
    load.assert_not_awaited()
    season = datetime.now(timezone.utc).year
    assert await n.get_last_notified_round(season) == 17
    await deliver_race_cards(db_session, season, [(111, 'ru', True)])
    await n.check_and_notify_race_recap(None)
    assert await n.get_last_notified_recap_round(season) is None
    load.return_value = ready
    await n.check_and_notify_race_recap(None)
    await n.check_and_notify_race_recap(None)
    assert await n.get_last_notified_recap_round(season) == 17
    batches = await (await db_session.conn.execute('SELECT event_key FROM telegram_delivery_batches')).fetchall()
    assert {row[0] for row in batches} == {
        *(f'race-photo:{season}:17:{user}' for user in (111, 222, -999)),
        f'race-recap-edit:{season}:17:111',
    }
    payload = await (await db_session.conn.execute('SELECT payload FROM delivery_payloads WHERE event_key=?', (f'race-recap-edit:{season}:17:111',))).fetchone()
    actions = json.loads(payload[0])['actions']
    assert [action['method'] for action in actions] == ['edit_message_caption']
    assert actions[0]['kwargs']['message_id'] == 111
    assert 'Круг 8' in actions[0]['kwargs']['caption'] and 'tg-spoiler' in actions[0]['kwargs']['caption']


@pytest.mark.asyncio
async def test_race_remains_pending_when_one_recipient_cannot_be_queued(db_session, report, monkeypatch):
    monkeypatch.setenv('TELEGRAM_RICH_MESSAGES', '0')
    monkeypatch.setattr(n, 'get_race_recap', AsyncMock(return_value={'items': []}))
    monkeypatch.setattr(n, 'safe_send_photo', AsyncMock(side_effect=[True, False]))
    await n.check_and_send_results(None)
    assert await n.get_last_notified_round(datetime.now(timezone.utc).year) is None


async def test_classification_inbox_language_favorites_and_spoilers(db_session, report, monkeypatch):
    from app.services import web_notifications as web

    async with db_session.transaction() as conn:
        await conn.execute("""INSERT INTO users(id,telegram_id,language,results_spoiler)
                              VALUES(1,111,'en',0),(2,222,'en',1),(3,333,'ru',0)""")
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0),(2,0),(3,0)")
        await conn.execute("INSERT INTO favorite_drivers VALUES(1,'VER'),(2,'VER'),(3,'VER')")
    monkeypatch.setattr(n, 'web_classification', web.classification)
    n.get_users_with_settings.return_value = []
    await n.check_and_send_results(None)
    year = datetime.now(timezone.utc).year
    results = n._normalize_sprint_results(classification(), {})
    titles = [('Test GP · Race results', 'Test GP · Итоги гонки')]
    for session, ru, en in [('QUALIFYING', 'Квалификация', 'Qualifying'),
                            ('SPRINT QUALIFYING', 'Спринт-квалификация', 'Sprint qualifying'),
                            ('SPRINT', 'Спринт', 'Sprint')]:
        assert await n._deliver_session_classification(None, year, 17, None, ru, session+' CLASSIFICATION', results)
        titles.append((f'Round 17 · {en}', f'Этап 17 · {ru}'))

    for uid in (1, 2, 3):
        items = await (await db_session.conn.execute(
            'SELECT title,body FROM web_notifications WHERE user_id=? ORDER BY id', (uid,))).fetchall()
        assert [item['title'] for item in items] == [ru if uid == 3 else en for en, ru in titles]
        for item in items:
            if uid == 2:
                assert item['body'] == 'Open the results when you’re ready.'
            else:
                heading = 'Ваше избранное' if uid == 3 else 'Your favorites'
                assert f'⭐ {heading}\nP1 · Test VER · Red Bull' in item['body']


@pytest.mark.parametrize("telegram", [True, False])
async def test_web_failure_retries_race_inbox_and_push_after_restart(db_session, report, monkeypatch, telegram):
    from app.services import web_notifications as web, telegram_outbox as outbox

    year = datetime.now(timezone.utc).year
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO users (id,telegram_id,notification_channel) VALUES(1,111,'telegram'),(2,222,'web')")
        await conn.execute("INSERT INTO web_notification_members VALUES(2,0)")
        await conn.execute("""INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at)
                              VALUES(2,'https://push.test','{}',0)""")
    monkeypatch.setattr(n, 'web_classification', web.classification)
    n.get_users_with_settings.return_value = [(111, 'UTC', 60, 1, 31, False)] if telegram else []
    with monkeypatch.context() as failed:
        failed.setattr(web, 'publish', AsyncMock(side_effect=RuntimeError('outage')))
        await n.check_and_send_results(None)
    key = f'race-photo:{year}:17:111'
    assert await outbox.delivery_counts(key) == ({'pending': 1} if telegram else {})
    assert await n.get_last_notified_round(year) is None
    assert await n.initialize_result_notification_state()
    for _ in range(2):
        await n.check_and_send_results(None)
    assert await n.get_last_notified_round(year) == 17
    assert await outbox.delivery_counts(key) == ({'pending': 1} if telegram else {})
    assert (await (await db_session.conn.execute("SELECT count(*) FROM web_notifications")).fetchone())[0] == 1
    assert (await (await db_session.conn.execute("SELECT count(*) FROM web_push_outbox")).fetchone())[0] == 1


async def test_restart_recovers_legacy_telegram_only_race_marker(db_session, report, monkeypatch):
    from app.services import web_notifications as web, telegram_outbox as outbox

    year = datetime.now(timezone.utc).year
    key = f'race-photo:{year}:17:111'
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO users (id,telegram_id) VALUES(1,111),(2,222)")
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0)")
    await outbox.enqueue(key, 'Existing', None, [(111, 'UTC')], datetime.now(timezone.utc).timestamp()+3600)
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE telegram_deliveries SET status='sent', message_id=88 WHERE event_key=?", (key,))
        await conn.execute("INSERT INTO web_notification_members VALUES(2,?)", (datetime.now(timezone.utc).timestamp(),))
    await n.set_last_notified_round(year, 17)
    monkeypatch.setattr(n, 'web_classification', web.classification)
    n.get_users_with_settings.return_value = [(111, 'UTC', 60, 1, 31, False)]
    assert await n.initialize_result_notification_state()
    assert await n.get_last_notified_round(year) == 16
    await n.check_and_send_results(None)
    assert await n.get_last_notified_round(year) == 17
    assert await outbox.delivery_counts(key) == {'sent': 1}
    rows = await (await db_session.conn.execute("SELECT user_id FROM web_notifications")).fetchall()
    assert [r["user_id"] for r in rows] == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize('age,previous,receipt,expected', [(3, 16, False, None), (3, 17, False, 16), (3, 17, True, None), (72, 16, False, 17)])
async def test_startup_preserves_recent_race_and_recovers_false_watermark(report, monkeypatch, age, previous, receipt, expected):
    report['race_start_utc'] = (datetime.now(timezone.utc) - timedelta(hours=age)).isoformat()
    monkeypatch.setattr(n, 'get_last_notified_round', AsyncMock(return_value=previous))
    setter = AsyncMock()
    monkeypatch.setattr(n, 'set_last_notified_round', setter)
    monkeypatch.setattr(n, '_result_delivery_started', AsyncMock(return_value=receipt))
    assert await n.initialize_result_notification_state()
    if expected is None:
        setter.assert_not_awaited()
    else:
        setter.assert_awaited_once_with(datetime.now(timezone.utc).year, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize('private', [True, False])
@pytest.mark.parametrize('language', ['ru', 'en'])
async def test_recap_command_uses_image_and_keeps_favorites_private(report, monkeypatch, private, language):
    from app.handlers import insights
    event = report
    monkeypatch.setattr(insights, 'get_season_schedule_short_async', AsyncMock(return_value=[event]))
    monkeypatch.setattr(insights, 'get_race_recap', AsyncMock(return_value={'status': 'ready', 'items': [], 'note': 'test'}))
    monkeypatch.setattr(insights, 'get_race_results_async', AsyncMock(return_value=classification()))
    monkeypatch.setattr(insights, 'get_users_favorites_for_notifications', n.get_users_favorites_for_notifications)
    monkeypatch.setattr(insights, 'get_driver_standings_async', n.get_driver_standings_async)
    monkeypatch.setattr(insights, 'get_constructor_standings_async', n.get_constructor_standings_async)
    monkeypatch.setattr(insights, 'create_f1_style_classification_image', n.create_f1_style_classification_image)
    monkeypatch.setattr(insights, '_web_button', AsyncMock(return_value=None))
    send = AsyncMock()
    monkeypatch.setattr(insights, 'send_card', send)
    message = SimpleNamespace(chat=SimpleNamespace(id=111, type='private' if private else 'group'), bot=None,
                              message_thread_id=None, answer=AsyncMock())
    with bot_locale(language):
        await insights._show_recap(message)
    card = send.await_args.args[2]
    assert card.blocks[1].type == 'photo'
    assert not any(block.type == 'table' for block in card.blocks)
    assert (('301 pts overall' if language == 'en' else 'всего 301') in str(card.model_dump())) is private


@pytest.mark.asyncio
@pytest.mark.parametrize('rich', [False, True])
async def test_race_delivery_keeps_classification_in_recipient_language(db_session, report, monkeypatch, rich):
    monkeypatch.setenv('TELEGRAM_RICH_MESSAGES', '1' if rich else '0')
    n.get_users_with_settings.return_value = [
        (111, 'UTC', 60, 1, 0, False, 0, 'ru'),
        (222, 'UTC', 60, 1, 0, False, 0, 'en'),
        (333, 'UTC', 60, 1, 0, True, 0, 'en'),
    ]
    n.get_all_group_chats.return_value = [-999]
    n.get_users_favorites_for_notifications.return_value[222] = {'drivers': ['VER'], 'teams': []}

    images = []

    def image(**kwargs):
        images.append(BOT_LANGUAGE.get())
        return io.BytesIO(bot_text('ИТОГИ ГОНКИ').encode())

    monkeypatch.setattr(n, 'create_f1_style_classification_image', image)
    await n.check_and_send_results(None)
    assert images == ['ru', 'en']
    season = datetime.now(timezone.utc).year
    for user in (111, 222, 333, -999):
        row = await (await db_session.conn.execute(
            'SELECT payload FROM delivery_payloads WHERE event_key=?', (f'race-photo:{season}:17:{user}',),
        )).fetchone()
        assert row is not None
        actions = json.loads(row[0])['actions']
        if user in (222, 333):
            text = str(actions)
            assert not re.search('[А-Яа-яЁё]', text)
            assert 'Race recap' not in text and 'Race highlights' not in text
            assert 'My review' in text
        if user == 333:
            assert actions[0]['kwargs']['has_spoiler'] is True


async def deliver_race_cards(database, season, users):
    await database.conn.executemany(
        "INSERT INTO users(telegram_id,language,race_recap_enabled,results_spoiler) VALUES(?,?,1,?)",
        users,
    )
    for telegram_id, _, _ in users:
        await database.conn.execute(
            "UPDATE telegram_deliveries SET status='sent',message_id=? WHERE event_key=?",
            (telegram_id, f'race-photo:{season}:17:{telegram_id}'),
        )
    await database.conn.commit()


@pytest.mark.asyncio
async def test_opted_in_highlights_are_personalized_and_localized(db_session, report, monkeypatch):
    n.get_users_with_settings.return_value = [
        (111, 'UTC', 60, 1, 0, False, 0, 'ru', True),
        (222, 'UTC', 60, 1, 0, False, 0, 'en', True),
    ]
    candidates = [dict(title='Круг 4: Max Verstappen получил 5-секундный штраф.', category='penalty', score=90, published=1, url='penalty', driver_code=''),
                  dict(title='VER retained pass', category='retained_overtake', score=80, published=2, url='ver', driver_code='VER')]
    monkeypatch.setattr(n, 'get_race_recap', AsyncMock(return_value={'status':'ready', 'items':[],
        'commentary': {'status': 'ready'}, 'chronicle': candidates[:1], 'highlight_candidates': candidates}))
    season = datetime.now(timezone.utc).year
    await n.check_and_send_results(None)
    await deliver_race_cards(db_session, season, [(111, 'ru', False), (222, 'en', False)])
    await n.check_and_notify_race_recap(None)
    for user in (111, 222):
        row = await (await db_session.conn.execute('SELECT payload FROM delivery_payloads WHERE event_key=?',
                     (f'race-recap-edit:{season}:17:{user}',))).fetchone()
        text = json.loads(row[0])['actions'][0]['kwargs']['caption']
        assert ('VER retained pass' in text) is (user == 111)
        if user == 222:
            assert 'Lap 4: Max Verstappen received a 5-second penalty.' in text
            assert not re.search('[А-Яа-яЁё]', text)


@pytest.mark.asyncio
async def test_same_race_recap_cache_keeps_both_languages(monkeypatch, tmp_path):
    from app import f1_data
    from app.services import race_recap

    monkeypatch.setattr(f1_data, '_REDIS_CLIENT', None)
    monkeypatch.setattr(f1_data, '_fallback_cache_dir', tmp_path)

    async def build(season, round_num):
        return {'items': [{'title': bot_text('{{0}} выиграл гонку', 'ANT')}]}

    source = AsyncMock(side_effect=build)
    monkeypatch.setattr(race_recap, '_build_race_recap', source)
    for language, title in [('ru', 'ANT выиграл гонку'), ('en', 'ANT won the race'), ('ru', 'ANT выиграл гонку')]:
        with bot_locale(language):
            result = await race_recap.get_race_recap(2088, 23)
        assert result['items'][0]['title'] == title
    assert source.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('web_only', [False, True])
async def test_confirmed_early_finish_unlocks_voting_and_ends_reminders(db_session, report, monkeypatch, web_only):
    from app.api import miniapp_api as api, web_notifications_api
    from app.services import web_notifications, reminder_status, telegram_outbox
    from fastapi import HTTPException

    now = datetime.now(timezone.utc)
    year = now.year
    report.pop('race_status')
    report['race_start_utc'] = (now - timedelta(hours=2, minutes=1)).isoformat()
    report['date'] = now.date().isoformat()
    monkeypatch.setattr(api, 'get_season_schedule_short_async', n.get_season_schedule_short_async)
    monkeypatch.setattr('app.f1_data.get_season_schedule_short_async', n.get_season_schedule_short_async)
    monkeypatch.setattr(api, 'get_season_schedule_short', lambda _: [report])
    monkeypatch.setattr(api.calendars, 'PUBLISHED', {})
    monkeypatch.setattr(api, 'get_race_results_async', n.get_race_results_async)
    await db_session.conn.execute('INSERT INTO users(id,telegram_id) VALUES(1,111)')
    await db_session.conn.execute('INSERT INTO web_notification_members VALUES(1,0)')
    await db_session.conn.commit()
    key = f'reminder:{year}:17:race:60'
    await web_notifications.publish(key, 'Race', 'Start', '/race-details', user_id=1,
                                    expires=(now - timedelta(hours=2, minutes=1)).timestamp())
    await telegram_outbox.enqueue(key + ':111', 'Start', None, [(111,'UTC')], now.timestamp()+1)
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE telegram_deliveries SET status='sent', message_id=100")
    vote = api.RaceVoteRequest(season=year, round=17, rating=5)
    with pytest.raises(HTTPException) as error:
        await api._validate_vote(vote)
    assert error.value.status_code == 409
    live_key = f'reminder-state:{key}:111:live'
    if web_only:
        await reminder_status.refresh_reminder_messages(now=now)
        assert await telegram_outbox.delivery_counts(live_key) == {'pending': 1}
        n.get_users_with_settings.return_value = []
        monkeypatch.setattr(n, 'web_classification', web_notifications.classification)
    await n.check_and_send_results(None)
    if web_only:
        assert not await telegram_outbox.delivery_counts(f'race-photo:{year}:17:111')
        assert await (await db_session.conn.execute(
            "SELECT 1 FROM web_notifications WHERE event_key=?", (f'{year}:17:race-results',))).fetchone()
    bot = AsyncMock()
    if web_only:
        await telegram_outbox.drain(bot, event_key=live_key)
        assert await telegram_outbox.delivery_counts(live_key) == {'cancelled': 1}
        bot.edit_message_text.assert_not_awaited()
    await api._validate_vote(vote)
    await api._validate_vote(api.DriverVoteRequest(season=year, round=17, driver_code='VER'))
    calendar = await api.api_season(season=year, completed_only=False, session_type='race')
    assert calendar['races'][0]['race_status'] == 'results_ready'
    assert 'race_status' not in report  # cached schedules must remain immutable
    await reminder_status.refresh_reminder_messages(now=now)
    assert await telegram_outbox.delivery_counts(f'reminder-state:{key}:111:finished') == {'pending': 1}
    if not web_only:
        assert not await telegram_outbox.delivery_counts(live_key)
    await telegram_outbox.drain(bot, event_key=f'reminder-state:{key}:111:finished')
    bot.edit_message_text.assert_awaited_once()
    assert 'Этап прошёл' in bot.edit_message_text.await_args.kwargs['text']
    items = (await web_notifications_api.inbox(before=0, user_id=1, category='reminders'))['items']
    assert items[0]['reminder']['finished']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['partial', 'timeout'])
async def test_short_recap_without_chronicle_does_not_wait_for_slow_recipient(db_session, report, monkeypatch, source):
    report['race_start_utc'] = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    n.get_users_with_settings.return_value = [(uid, 'UTC', 60, 1, 0, True, 0, 'ru', True) for uid in (111, 222)]
    load = AsyncMock(return_value={'status':'partial', 'items':[{'title':'Confirmed','text':'Verified'}]})
    if source == 'timeout':
        load.side_effect = TimeoutError
    monkeypatch.setattr(n, 'get_race_recap', load)
    await n.check_and_send_results(None)
    season = datetime.now(timezone.utc).year
    await deliver_race_cards(db_session, season, [(111,'ru',True), (222,'ru',True)])
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE telegram_deliveries SET status='retry',message_id=NULL WHERE telegram_id=222")
    for _ in range(2):
        await n.check_and_notify_race_recap(None)
    assert await n.get_last_notified_recap_round(season) is None
    async with db_session.transaction() as conn:
        rows = await (await conn.execute("SELECT payload FROM delivery_payloads WHERE event_key LIKE 'race-recap-edit:%'")).fetchall()
        assert len(rows) == 1
        kwargs = json.loads(rows[0][0])['actions'][0]['kwargs']
        assert kwargs['message_id'] == 111 and 'tg-spoiler' in kwargs['caption']
        assert ('Verified' if source == 'partial' else 'VER') in kwargs['caption']
        await conn.execute("UPDATE telegram_deliveries SET status='sent',message_id=222 WHERE telegram_id=222")
    await n.check_and_notify_race_recap(None)
    assert await n.get_last_notified_recap_round(season) == 17
    assert (await (await db_session.conn.execute(
        "SELECT COUNT(*) FROM delivery_payloads WHERE event_key LIKE 'race-recap-edit:%'")).fetchone())[0] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('opt_out', [False, True])
async def test_recap_updates_original_rich_card_unless_disabled(db_session, report, monkeypatch, opt_out):
    from app.services import telegram_outbox as outbox
    monkeypatch.setenv('TELEGRAM_RICH_MESSAGES', '1')
    n.get_users_with_settings.return_value = [(111, 'UTC', 60, 1, 31, False)]
    monkeypatch.setattr(n, 'get_race_recap', AsyncMock(return_value={
        'status': 'ready', 'commentary': {'status': 'ready'},
        'items': [{'title': 'Winner', 'text': 'Verified'}],
    }))
    season = datetime.now(timezone.utc).year
    await n.check_and_send_results(None)
    await deliver_race_cards(db_session, season, [(111, 'ru', False)])
    await n.check_and_notify_race_recap(None)
    if opt_out:
        async with db_session.transaction() as conn:
            await conn.execute('UPDATE users SET race_recap_enabled=0 WHERE telegram_id=111')
    key = f'race-recap-edit:{season}:17:111'
    bot = AsyncMock()
    bot.edit_message_text.return_value.message_id = 111
    await outbox.drain(bot, event_key=key)
    if opt_out:
        bot.edit_message_text.assert_not_awaited()
        assert await outbox.delivery_counts(key) == {'cancelled': 1}
    else:
        assert await outbox.delivery_counts(key) == {'sent': 1}
        bot.edit_message_text.assert_awaited_once()
        edit = bot.edit_message_text.await_args.kwargs
        blocks = edit['rich_message'].blocks
        assert edit['message_id'] == 111 and any(b.type == 'photo' for b in blocks)
        assert 'Verified' in blocks[-1].text
