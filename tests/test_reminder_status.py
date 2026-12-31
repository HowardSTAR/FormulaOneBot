"""Reminder lifecycle with a local outbox and fake Telegram; no working DB/API."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import EditMessageText

from app.db import Database
from app.services import reminder_status as status, telegram_outbox as outbox
from app.utils.notifications import get_notification_text, format_time_left

NOW = datetime(2026, 10, 2, 12, tzinfo=timezone.utc)


def event(kind='practice1', ago=38, **extra):
    return {'round': 16, 'event_name': 'Test <GP>', 'location': 'Sakhir & track',
            f'{kind}_start_utc': (NOW-timedelta(minutes=ago)).isoformat(), **extra}


@pytest.mark.parametrize('kind', status.SESSION_MINUTES)
def test_boundaries_and_no_negative_timer_for_every_session(kind):
    race = event(kind, ago=0)
    start = status.parse_utc(race[f'{kind}_start_utc'])
    assert status.session_phase(race, kind, start-timedelta(microseconds=1)) == ('before', False)
    assert status.session_phase(race, kind, start) == ('live', True)
    end = start+timedelta(minutes=status.SESSION_MINUTES[kind])
    assert status.session_phase(race, kind, end-timedelta(microseconds=1)) == ('live', True)
    assert status.session_phase(race, kind, end) == ('finished', True)
    for minutes, phrase in [(0, 'УЖЕ ИДЁТ'), (-38, 'УЖЕ ИДЁТ'),
                            (-status.SESSION_MINUTES[kind], 'Этап прошёл' if kind == 'race' else 'Сессия прошла')]:
        text = get_notification_text(race, 'Europe/Moscow', minutes, event_kind=kind)
        assert phrase in text
        assert 'format="r"' not in text and 'назад' not in text and 'Скоро' not in text
        assert 'Test &lt;GP&gt;' in text and 'Sakhir &amp; track' in text


def test_explicit_completion_cancellation_and_live_override_estimates():
    for kind, status_key in status.STATUS_KEYS.items():
        assert status.session_phase(event(kind, ago=1, **{status_key:'results_ready'}), kind, NOW) == ('finished', False)
        assert status.session_phase(event(kind, ago=240, **{status_key:'in_progress'}), kind, NOW) == ('live', False)
        assert status.session_phase(event(kind, ago=240, **{status_key:'suspended'}), kind, NOW) == ('live', False)
    assert status.session_phase(event(is_cancelled=True), 'practice1', NOW) == ('cancelled', False)
    assert status.session_phase({}, 'race', NOW) == ('unknown', False)
    assert status.parse_utc('broken') is None
    assert status.parse_utc('2026-10-02T15:00:00+03:00') == NOW
    assert status.parse_utc('2026-10-02T12:00:00') == NOW
    race = event(practice1_end_utc=NOW.isoformat())
    assert status.session_phase(race, 'practice1', NOW) == ('finished', False)
    text = get_notification_text(race, 'UTC', -38, event_kind='practice1', for_group=True)
    assert 'Сессия прошла' in text and 'расписанию' not in text and 'Начало' not in text
    assert format_time_left(-1) == 'УЖЕ ИДЁТ'
    assert format_time_left(.5) == 'Менее чем через минуту'


@pytest_asyncio.fixture
async def lifecycle(temp_db_path, monkeypatch):
    database = Database(temp_db_path)
    await database.connect()
    await database.init_tables()
    await database.conn.executemany('INSERT INTO users(telegram_id,timezone) VALUES(?,?)', [(1,'Europe/Moscow'),(2,'UTC')])
    await database.conn.execute('INSERT INTO group_chats(chat_id) VALUES(-100)')
    await database.conn.commit()
    monkeypatch.setattr(outbox, 'db', database)
    monkeypatch.setattr(status, 'utc_now', lambda: NOW)
    monkeypatch.setattr(outbox, 'time', SimpleNamespace(time=lambda: status.utc_now().timestamp()))
    schedule = AsyncMock(return_value=[event()])
    monkeypatch.setattr('app.f1_data.get_season_schedule_short_async', schedule)
    yield database, schedule
    await database.close()


async def receipt(chat=1, kind='practice1', message_id=123, delivery_status='sent', minutes=60):
    # Legacy receipt: no lifecycle metadata is required on the original message.
    key = f'reminder:2026:16:{kind}:{minutes}:{chat}'
    await outbox.enqueue(key, 'Old reminder', None, [(chat,'Europe/Moscow')], NOW.timestamp()+86400)
    async with outbox.connection() as conn:
        await conn.execute('UPDATE telegram_deliveries SET status=?,message_id=? WHERE event_key=?',
                           (delivery_status, message_id, key))
        await conn.commit()
    return key


@pytest.mark.asyncio
async def test_restart_updates_same_private_and_group_messages_without_resending(lifecycle, monkeypatch):
    keys = [await receipt(1), await receipt(-100)]
    bot = SimpleNamespace(edit_message_text=AsyncMock(), send_message=AsyncMock())
    await status.refresh_reminder_messages()
    await status.refresh_reminder_messages()  # Restart/poll does not create duplicate jobs.
    await outbox.drain(bot)
    await outbox.drain(bot)
    assert bot.edit_message_text.await_count == 2
    for call in bot.edit_message_text.await_args_list:
        assert call.kwargs['message_id'] == 123 and 'УЖЕ ИДЁТ' in call.kwargs['text']
        assert 'disable_notification' not in call.kwargs
        assert ('Начало было в' in call.kwargs['text']) == (call.kwargs['chat_id'] > 0)
    later = NOW+timedelta(minutes=23)
    monkeypatch.setattr(status, 'utc_now', lambda: later)
    await status.refresh_reminder_messages()
    await outbox.drain(bot)
    assert bot.edit_message_text.await_count == 4
    assert all('Сессия прошла' in call.kwargs['text'] for call in bot.edit_message_text.await_args_list[-2:])
    bot.send_message.assert_not_awaited()
    for key in keys:
        assert await outbox.delivery_counts(key) == {'sent':1}
        assert await outbox.delivery_counts(f'reminder-state:{key}:finished') == {'sent':1}


@pytest.mark.parametrize("kind,minutes,route,code", [
    ("sprint", 31, "sprint-results", 20020),
    ("sprint_quali", 46, "sprint-quali-results", 20010),
    ("quali", 61, "quali-results", 20000),
])
@pytest.mark.parametrize("channel", ["telegram", "web"])
async def test_published_results_supersede_queued_live_edit(lifecycle, kind, minutes, route, code, channel):
    database, schedule = lifecycle
    session = event(kind, ago=minutes)
    schedule.return_value = [session]
    source = await receipt(kind=kind)
    await status.refresh_reminder_messages()
    live = f'reminder-state:{source}:live'
    assert await outbox.delivery_counts(live) == {'pending': 1}
    if channel == "telegram":
        await outbox.enqueue(f"classification:2026:16:{code}:1", "Results", None, [(1, 'UTC')], NOW.timestamp()+60)
    else:
        async with database.transaction() as conn:
            await conn.execute("INSERT INTO web_notification_events VALUES(?,?)", (f"2026:16:{route}", NOW.timestamp()))
    bot = AsyncMock()
    await outbox.drain(bot, event_key=live)
    bot.edit_message_text.assert_not_awaited()
    assert await outbox.delivery_counts(live) == {'cancelled': 1}
    for _ in range(2):
        await status.refresh_reminder_messages()
        await outbox.drain(bot, event_key=f'reminder-state:{source}:finished')
    bot.edit_message_text.assert_awaited_once()
    assert "Сессия прошла" in bot.edit_message_text.await_args.kwargs['text']
    assert status.STATUS_KEYS[kind] not in session
    override = {**session, status.STATUS_KEYS[kind]: "suspended"}
    assert await status.with_published_finish(override, 2026, NOW) == override


@pytest.mark.asyncio
async def test_skip_unconfirmed_archived_future_testing_and_missing_schedule(lifecycle):
    database, schedule = lifecycle
    await receipt(1, message_id=None)
    await receipt(2, delivery_status='unknown')
    await receipt(2, minutes=30)
    await database.conn.execute('UPDATE users SET archived_at=CURRENT_TIMESTAMP WHERE telegram_id=2')
    await database.conn.commit()
    await status.refresh_reminder_messages()
    schedule.return_value = [event(ago=-15), event(is_testing=True), {'round':1}]
    await status.refresh_reminder_messages()
    schedule.side_effect = RuntimeError('source unavailable')
    await status.refresh_reminder_messages()
    async with outbox.connection() as conn:
        count = await (await conn.execute("SELECT COUNT(*) FROM telegram_delivery_batches WHERE event_key LIKE 'reminder-state:%'")).fetchone()
    assert count[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['unchanged','deleted','network','rate_limit'])
async def test_edit_failures_never_send_a_replacement_and_retry_only_safe_edits(lifecycle, failure):
    key = await receipt()
    await status.refresh_reminder_messages()
    method = EditMessageText(chat_id=1, message_id=123, text='test')
    exceptions = {
        'unchanged': TelegramBadRequest(method=method, message='Bad Request: message is not modified'),
        'deleted': TelegramBadRequest(method=method, message='Bad Request: message to edit not found'),
        'network': TelegramNetworkError(method=method, message='timeout'),
        'rate_limit': TelegramRetryAfter(method=method, message='wait', retry_after=60),
    }
    bot = SimpleNamespace(edit_message_text=AsyncMock(side_effect=[exceptions[failure], True]), send_message=AsyncMock())
    await outbox.drain(bot)
    edit_key = f'reminder-state:{key}:live'
    expected = {'unchanged':'sent','deleted':'cancelled','network':'retry','rate_limit':'retry'}[failure]
    assert await outbox.delivery_counts(edit_key) == {expected:1}
    if expected == 'retry':
        async with outbox.connection() as conn:
            await conn.execute('UPDATE telegram_deliveries SET next_attempt=0 WHERE event_key=?', (edit_key,))
            await conn.commit()
        await outbox.drain(bot)
        assert await outbox.delivery_counts(edit_key) == {'sent':1}
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_late_live_edit_cannot_overwrite_finished_status(lifecycle, monkeypatch):
    key = await receipt()
    await status.refresh_reminder_messages()
    later = NOW+timedelta(hours=2)
    monkeypatch.setattr(status, 'utc_now', lambda: later)
    await status.refresh_reminder_messages()
    bot = SimpleNamespace(edit_message_text=AsyncMock(), send_message=AsyncMock())
    await outbox.drain(bot)
    bot.edit_message_text.assert_awaited_once()
    assert 'Сессия прошла' in bot.edit_message_text.await_args.kwargs['text']
    assert await outbox.delivery_counts(f'reminder-state:{key}:live') == {'cancelled':1}
    assert await outbox.delivery_counts(f'reminder-state:{key}:finished') == {'sent':1}


@pytest.mark.asyncio
async def test_bounded_polls_do_not_starve_remaining_recipients(lifecycle):
    await receipt(1)
    await receipt(2)
    await status.refresh_reminder_messages(batch_size=1)
    await status.refresh_reminder_messages(batch_size=1)
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    await outbox.drain(bot)
    assert bot.edit_message_text.await_count == 2


@pytest.mark.asyncio
async def test_edit_requires_matching_original_receipt(lifecycle):
    from app.services.delivery_adapters import queue_actions
    key = await receipt()
    await queue_actions(f'reminder-state:{key}:live', [{'method':'edit_message_text','kwargs':{
        'message_id':999, '_reminder':{'source_key':key}}}], [(1,'UTC')], NOW.timestamp()+86400)
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    await outbox.drain(bot)
    bot.edit_message_text.assert_not_awaited()
    assert await outbox.delivery_counts(f'reminder-state:{key}:live') == {'cancelled':1}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['quali', 'sprint_quali'])
async def test_prediction_closing_updates_each_recipient_after_restart(lifecycle, monkeypatch, kind):
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
    _, schedule = lifecycle
    schedule.return_value = [event(kind, ago=10, quali_start_utc=(NOW+timedelta(hours=4)).isoformat())
                             if kind == 'sprint_quali' else event(kind, ago=10)]
    key = 'prediction:closing:2026:16'
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text='🔮 Сделать прогноз', web_app=WebAppInfo(url='https://example.test/predictions?tab=form'))]])
    await outbox.enqueue(key, 'Old countdown', keyboard, [(1,'UTC'), (2,'UTC')], NOW.timestamp()+86400)
    async with outbox.connection() as conn:
        await conn.execute("UPDATE users SET language='en' WHERE telegram_id=2")
        await conn.execute("UPDATE telegram_deliveries SET status='sent',message_id=telegram_id+100 WHERE event_key=?", (key,))
        await conn.commit()
    bot = SimpleNamespace(edit_message_text=AsyncMock(), send_message=AsyncMock())
    qualifying = NOW
    if kind == "sprint_quali":
        # Sprint qualifying must not mark the race prediction as closed.
        await status.refresh_reminder_messages()
        await outbox.drain(bot)
        bot.edit_message_text.assert_not_awaited()
        qualifying += timedelta(hours=4, minutes=10)
        monkeypatch.setattr(status, "utc_now", lambda: qualifying)
    await status.refresh_reminder_messages(batch_size=1)
    await status.refresh_reminder_messages(batch_size=1)
    await outbox.drain(bot)
    assert bot.edit_message_text.await_count == 2
    for call in bot.edit_message_text.await_args_list:
        english = call.kwargs['chat_id'] == 2
        active, closed = ('is underway', 'Predictions are closed') if english else ('идёт', 'Приём прогнозов закрыт')
        assert active in call.kwargs['text'] and closed in call.kwargs['text']
        assert 'Test &lt;GP&gt;' in call.kwargs['text']
        assert 'format="r"' not in call.kwargs['text'] and 'назад' not in call.kwargs['text']
        button = call.kwargs['reply_markup'].inline_keyboard[0][0]
        assert button.text == ('🔮 My prediction' if english else '🔮 Мой прогноз')
        assert button.web_app.url.endswith('?tab=form')
        assert call.kwargs['message_id'] == call.kwargs['chat_id'] + 100
    monkeypatch.setattr(status, 'utc_now', lambda: qualifying+timedelta(hours=2))
    await status.refresh_reminder_messages()
    await status.refresh_reminder_messages()
    await outbox.drain(bot)
    assert bot.edit_message_text.await_count == 4
    assert all(('has ended' if call.kwargs['chat_id'] == 2 else 'закончилась') in call.kwargs['text']
               for call in bot.edit_message_text.await_args_list[-2:])
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_prediction_late_live_edit_never_overwrites_finished(lifecycle, monkeypatch):
    _, schedule = lifecycle
    schedule.return_value = [event('quali', ago=10)]
    key = 'prediction:closing:2026:16'
    await outbox.enqueue(key, 'Old', None, [(1,'UTC')], NOW.timestamp()+86400)
    async with outbox.connection() as conn:
        await conn.execute("UPDATE telegram_deliveries SET status='sent',message_id=123 WHERE event_key=?", (key,))
        await conn.commit()
    await status.refresh_reminder_messages()
    monkeypatch.setattr(status, 'utc_now', lambda: NOW+timedelta(hours=2))
    await status.refresh_reminder_messages()
    bot = SimpleNamespace(edit_message_text=AsyncMock(), send_message=AsyncMock())
    await outbox.drain(bot)
    bot.edit_message_text.assert_awaited_once()
    assert 'закончилась' in bot.edit_message_text.await_args.kwargs['text']
    assert await outbox.delivery_counts(f'prediction-state:{key}:1:live') == {'cancelled': 1}
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_schedule_revision_cancels_pending_and_updates_receipts_once(lifecycle, monkeypatch):
    from app.services.schedule_changes import observe

    database, schedule = lifecycle
    original = (NOW + timedelta(hours=1)).replace(microsecond=0)
    changed = original + timedelta(hours=2)
    initial = dict(event(), practice1_start_utc=original.isoformat())
    await observe(2026, [initial], NOW)
    delivered = await receipt(1)
    pending = await receipt(2, delivery_status='pending')
    await database.conn.execute("UPDATE users SET reminder_sessions=0 WHERE telegram_id=2")
    await database.conn.commit()
    monkeypatch.setenv('MINI_APP_URL', 'https://example.test')
    bot = SimpleNamespace(edit_message_text=AsyncMock(), send_message=AsyncMock(return_value=SimpleNamespace(message_id=50)))

    schedule.return_value = [dict(initial, practice1_start_utc=changed.isoformat())]
    await status.refresh_reminder_messages()
    await status.refresh_reminder_messages()
    await outbox.drain(bot)

    assert await outbox.delivery_counts(pending) == {'cancelled': 1}
    assert await outbox.delivery_counts(f'reminder-state:{delivered}:rescheduled:v1') == {'sent': 1}
    assert bot.edit_message_text.await_args.kwargs['message_id'] == 123
    assert 'Время старта изменилось' in bot.edit_message_text.await_args.kwargs['text']
    assert [call.kwargs['chat_id'] for call in bot.send_message.await_args_list] == [1]

    schedule.return_value = [dict(initial, practice1_start_utc=None, practice1_status='cancelled')]
    await status.refresh_reminder_messages()
    await outbox.drain(bot)
    assert await outbox.delivery_counts(f'reminder-state:{delivered}:cancelled:v2') == {'sent': 1}
    assert 'отмен' in bot.edit_message_text.await_args.kwargs['text']
    assert [call.kwargs['chat_id'] for call in bot.send_message.await_args_list] == [1, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['quali', 'sprint_quali'])
async def test_qualification_and_forecast_share_one_message_and_respect_saved_forecast(lifecycle, monkeypatch, kind):
    from app.services.delivery_adapters import queued_message
    from app.services.schedule_changes import observe
    from app.services.session_alerts import forecast_note
    from app.utils.mini_app_links import mini_app_button

    database, _ = lifecycle
    start = (NOW + timedelta(hours=2)).replace(microsecond=0)
    sprint = kind == 'sprint_quali'
    key = 'prediction:closing:2026:16' + (':sprint' if sprint else '')
    await observe(2026, [event(kind, ago=-120)], NOW)
    await database.conn.execute("UPDATE users SET notify_before=120 WHERE telegram_id IN (1,2)")
    await database.conn.execute("""INSERT INTO race_predictions
        (user_id,season,round,pole_driver,winner_driver,second_driver,third_driver,fourth_driver,
         fifth_driver,fastest_lap_driver,first_retirement_driver,safety_car)
        SELECT id,2026,16,'A','A','B','C','D','E','F','G',0 FROM users WHERE telegram_id=2""")
    if sprint:
        await database.conn.execute("UPDATE race_predictions SET sprint_pole_driver='A', sprint_winner_driver='B'")
    await database.conn.commit()
    monkeypatch.setenv('MINI_APP_URL', 'https://example.test')
    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=50)))
    keyboard = await mini_app_button(bot, "Расписание уик-энда", "/race-details")
    await outbox.enqueue(key, 'Forecast deadline', None, [(1, 'UTC'), (2, 'UTC')], start.timestamp())
    for chat in (1, 2):
        await queued_message(bot, chat, 'Квалификация скоро начнётся', delivery_key=f'reminder:2026:16:{kind}:120',
                             expires=start.timestamp(), reply_markup=keyboard, _forecast_deadline=[2026, 16])

    await outbox.drain(bot)

    sent = {call.kwargs['chat_id']: call.kwargs for call in bot.send_message.await_args_list}
    assert len(bot.send_message.await_args_list) == 2
    assert forecast_note('ru', kind) in sent[1]['text']
    assert len(sent[1]['reply_markup'].inline_keyboard) == 3
    assert sent[1]['reply_markup'].inline_keyboard[-1][0].callback_data.startswith('predict:')
    assert forecast_note('ru', kind) not in sent[2]['text']
    assert len(sent[2]['reply_markup'].inline_keyboard) == 1
    assert await outbox.delivery_counts(key) == {'cancelled': 2}


@pytest.mark.asyncio
async def test_sprint_closing_updates_only_the_sprint_message(lifecycle):
    _, schedule = lifecycle
    schedule.return_value = [event('sprint_quali', ago=10, quali_start_utc=(NOW+timedelta(days=1)).isoformat())]
    for message_id, suffix in [(101, ''), (102, ':sprint:v2')]:
        key = 'prediction:closing:2026:16' + suffix
        await outbox.enqueue(key, 'Countdown', None, [(1, 'UTC')], NOW.timestamp()+86400)
        async with outbox.connection() as conn:
            await conn.execute("UPDATE telegram_deliveries SET status='sent',message_id=? WHERE event_key=?", (message_id, key))
            await conn.commit()
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    await status.refresh_reminder_messages()
    await outbox.drain(bot)
    bot.edit_message_text.assert_awaited_once()
    edit = bot.edit_message_text.await_args.kwargs
    assert edit['message_id'] == 102 and 'на спринт закрыт' in edit['text']


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,action,suffix", [
    ("sprint_quali", "closing", ":sprint"), ("quali", "closing", ""), ("quali", "open", ""),
])
@pytest.mark.parametrize('back_to_original', [False, True])
async def test_deadline_suppresses_stale_telegram_and_push_after_two_moves(
    lifecycle, kind, action, suffix, back_to_original,
):
    from app.services.schedule_changes import current_delivery, observe

    database, _ = lifecycle
    start = NOW + timedelta(hours=2)
    delay = 0 if back_to_original else 60
    for revision, minutes in enumerate((0, 30, delay)):
        await observe(2026, [event(kind, ago=-120-minutes)], NOW+timedelta(seconds=revision))
    key = f'prediction:{action}:2026:16{suffix}'
    await outbox.enqueue(key, 'Stale', None, [(1, 'UTC')], start.timestamp())
    bot = SimpleNamespace(send_message=AsyncMock())
    await outbox.drain(bot)
    bot.send_message.assert_not_awaited()
    assert await outbox.delivery_counts(key) == {'cancelled': 1}
    push = f'prediction-{action}:2026:16{suffix}'
    assert not await current_delivery(database.conn, push, start.timestamp())
    assert await current_delivery(database.conn, push + ':v2', (start+timedelta(minutes=delay)).timestamp())


@pytest.mark.parametrize('phase', ['cancelled', 'postponed'])
async def test_pending_prediction_cancelled_and_sent_deadline_edited_without_start(lifecycle, phase, monkeypatch):
    from app.services.schedule_changes import current_delivery, observe

    database, schedule = lifecycle
    original = event('quali', ago=-120)
    await observe(2026, [original], NOW)
    schedule.return_value = [{**original, 'quali_start_utc': None, 'qualifying_status': phase}]
    expires = (NOW + timedelta(hours=2)).timestamp()
    opening = 'prediction:open:2026:16'
    closing = 'prediction:closing:2026:16'
    for key in (opening, closing):
        await outbox.enqueue(key, 'Old', None, [(1, 'UTC'), (2, 'UTC')], expires)
    async with database.transaction() as conn:
        await conn.execute("UPDATE telegram_deliveries SET status='sent',message_id=11 WHERE telegram_id=2")
    monkeypatch.setattr('app.utils.mini_app_links.mini_app_button', AsyncMock(return_value=None))
    bot = AsyncMock()
    for _ in range(2):
        await status.refresh_reminder_messages(now=NOW)
    for key in (opening, closing):
        await outbox.drain(bot, event_key=key)
        assert await outbox.delivery_counts(key) == {'cancelled': 1, 'sent': 1}
        assert not await current_delivery(database.conn, key.replace(':', '-', 1), expires)
        edit_key = f'prediction-state:{key}:2:{phase}:v1'
        await outbox.drain(bot, event_key=edit_key)
        assert await outbox.delivery_counts(edit_key) == {'sent': 1}
    bot.send_message.assert_not_awaited()
    assert bot.edit_message_text.await_count == 2
    assert all(call.kwargs['message_id'] == 11 for call in bot.edit_message_text.await_args_list)


async def test_race_day_exception_only_allows_configured_deadline(lifecycle, monkeypatch):
    from app.services.schedule_changes import current_delivery, observe

    database, _ = lifecycle
    race = NOW + timedelta(days=1)
    cutoff = race - timedelta(minutes=45)
    monkeypatch.setenv('PREDICTION_RACE_DAY_EXCEPTION', f'2026:16:{race.date()}')
    monkeypatch.setenv('PREDICTION_RACE_DAY_EXCEPTION_UNTIL', cutoff.isoformat())
    await observe(2026, [event('quali', ago=-120, race_start_utc=race.isoformat())], NOW)
    for action in ('open', 'closing'):
        key = f'prediction-{action}:2026:16'
        assert await current_delivery(database.conn, key, cutoff.timestamp())
        assert not await current_delivery(database.conn, key, race.timestamp())
        assert not await current_delivery(database.conn, key, (NOW+timedelta(hours=2)).timestamp())
        await outbox.enqueue(key.replace('-', ':', 1), 'Correct', None, [(1, 'UTC')], cutoff.timestamp())
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 14
    await outbox.drain(bot)
    assert bot.send_message.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['quali', 'sprint_quali', 'opening'])
async def test_real_prediction_button_changes_in_both_languages(lifecycle, monkeypatch, kind):
    from app.services import prediction_notifications as predictions

    database, schedule = lifecycle
    monkeypatch.setenv('MINI_APP_URL', 'https://example.test?source=telegram')
    monkeypatch.setattr(predictions, 'publish_web', AsyncMock())
    monkeypatch.setattr(predictions, 'was_reminder_sent', AsyncMock(return_value=False))
    await database.conn.execute("UPDATE users SET language='en' WHERE telegram_id=2")
    await database.conn.commit()
    race = event('quali', ago=-120, season=2026, practice1_start_utc=(NOW-timedelta(days=1)).isoformat())
    sprint = kind == 'sprint_quali'
    if sprint:
        race['sprint_quali_start_utc'] = race['quali_start_utc']
        race['quali_start_utc'] = (NOW+timedelta(days=1)).isoformat()
    schedule.return_value = [race]
    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=7)), edit_message_text=AsyncMock())
    users = [(1, 'UTC'), (2, 'UTC')]
    if kind == 'opening':
        monkeypatch.setattr('app.services.championship.enrich_event', AsyncMock(return_value=race))
        await predictions._send_prediction_opened(bot, race, users)
    else:
        await predictions._send_prediction_closing(bot, race, users, sprint=sprint)
    original = {c.kwargs['chat_id']: c.kwargs['reply_markup'].inline_keyboard[0][0]
                for c in bot.send_message.await_args_list}
    assert [original[i].text.removeprefix('🔮 ') for i in (1, 2)] == ['Сделать прогноз', 'Make a prediction']
    monkeypatch.setattr(status, 'utc_now', lambda: NOW+timedelta(hours=2))
    await status.refresh_reminder_messages()
    await outbox.drain(bot)
    assert bot.edit_message_text.await_count == 2
    for call in bot.edit_message_text.await_args_list:
        uid = call.kwargs['chat_id']
        button = call.kwargs['reply_markup'].inline_keyboard[0][0]
        assert button.text == ('🔮 My prediction' if uid == 2 else '🔮 Мой прогноз')
        assert button.web_app.url == original[uid].web_app.url
        assert button.style == original[uid].style
