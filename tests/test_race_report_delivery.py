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
        'web_classification': None, 'publish_web': None, 'mini_app_button': None,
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
