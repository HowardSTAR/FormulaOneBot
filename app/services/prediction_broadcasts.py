"""Confirmed broadcasts of saved prediction results to Telegram and the web inbox."""
import hashlib
import html
import json
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone


from app.db import db
from app.services.companion import delivery_allowed
from app.services.prediction_notifications import prediction_results_message
from app.services.telegram_outbox import store_english_text
from app.utils.localized_text import bot_locale, bot_text
from app.utils.mini_app_links import mini_app_button
from app.utils.telegram_presentation import personal_buttons

RESULT_FIELDS = (
    'pole_driver', 'winner_driver', 'second_driver', 'third_driver',
    'fourth_driver', 'fifth_driver', 'fastest_lap_driver',
    'first_retirement_driver', 'safety_car',
)


@asynccontextmanager
async def connection():
    async with db.session(timeout=30) as conn:
        yield conn


async def snapshot(conn, season, round_num):
    actual = await (await conn.execute(
        'SELECT * FROM prediction_round_results WHERE season=? AND round=?',
        (season, round_num),
    )).fetchone()
    if actual is None:
        raise ValueError('Этап ещё не рассчитан. Сначала дождитесь расчёта прогнозов.')
    rows = await (await conn.execute(
        '''SELECT rp.user_id,rp.points,rp.max_points,rp.sprint_pole_driver,
                  rp.sprint_winner_driver,pp.display_name
           FROM race_predictions rp LEFT JOIN prediction_profiles pp ON pp.user_id=rp.user_id
           WHERE rp.season=? AND rp.round=?
           ORDER BY rp.points DESC,rp.updated_at ASC,pp.display_name COLLATE NOCASE,rp.user_id''',
        (season, round_num),
    )).fetchall()
    if any(row['points'] is None or row['max_points'] is None for row in rows):
        raise ValueError('Есть нерассчитанные прогнозы. Сначала завершите расчёт этапа.')
    top = [{**dict(row), 'display_name': row['display_name'] or f"Участник #{row['user_id']}"}
           for row in rows[:3]]
    fields = list(RESULT_FIELDS)
    if any(actual[key] is not None or any(row[key] is not None for row in rows)
           for key in ('sprint_pole_driver', 'sprint_winner_driver')):
        fields.extend(('sprint_pole_driver', 'sprint_winner_driver'))
    provisional = any(actual[key] is None for key in fields)
    event = {'season': season, 'round': round_num, 'event_name': actual['event_name']}
    title, text = prediction_results_message(
        {**event, 'event_name': f"{actual['event_name']} · {season}, этап {round_num}"},
        top, provisional=provisional,
    )
    with bot_locale("en"):
        english_top = [{**row, 'display_name': saved['display_name'] or f"Participant #{row['user_id']}"}
                       for row, saved in zip(top, rows)]
        english_title, english_text = prediction_results_message(
            {**event, 'event_name': f"{actual['event_name']} · {season}, round {round_num}"},
            english_top, provisional=provisional,
        )
    # Content and every participant's result define a version, never a click or recovery ID.
    version = {'event': event, 'answers': {key: actual[key] for key in fields},
               'results': sorted((dict(row) for row in rows), key=lambda row: row['user_id']),
               'text': text}
    fingerprint = hashlib.sha256(json.dumps(version, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {'season': season, 'round': round_num, 'event_name': actual['event_name'],
            'fingerprint': fingerprint, 'title': title, 'text': text,
            'english_title': english_title, 'english_text': english_text,
            'body': html.unescape(re.sub(r'<[^>]*>', '', text)),
            'provisional': provisional, 'participants': len(rows)}


def event_key(result):
    return f"prediction:results-manual:{result['season']}:{result['round']}:{result['fingerprint']}"


async def recipients(conn, result):
    """Preview and confirmation use the same stage, topic and channel rules."""
    key = event_key(result)
    users = await (await conn.execute(
        '''SELECT u.id,u.telegram_id,u.timezone,u.language,u.notification_topics,u.notification_channel,
                  m.user_id AS inbox,b.telegram_id AS blocked
           FROM race_predictions r JOIN users u ON u.id=r.user_id
           LEFT JOIN web_notification_members m ON m.user_id=u.id
           LEFT JOIN telegram_blocks b ON b.telegram_id=u.telegram_id
           WHERE r.season=? AND r.round=? AND u.archived_at IS NULL''',
        (result['season'], result['round']),
    )).fetchall()
    telegram, web = [], []
    for user in users:
        if (user['telegram_id'] and not user['blocked']
                and await delivery_allowed(conn, user, key, 'telegram', submitted=True)):
            telegram.append(user)
        if user['inbox'] and await delivery_allowed(conn, user, key, 'inbox', submitted=True):
            web.append((user, await delivery_allowed(conn, user, key, 'web', submitted=True)))
    return telegram, web


async def counts(conn, key):
    telegram = (await (await conn.execute(
        'SELECT COUNT(*) FROM telegram_deliveries WHERE event_key=?', (key,),
    )).fetchone())[0]
    web = (await (await conn.execute(
        'SELECT COUNT(*) FROM web_notifications WHERE event_key=?', (key,),
    )).fetchone())[0]
    return {'telegram': telegram, 'web': web}


async def preview(season, round_num):
    async with connection() as conn:
        await conn.execute('BEGIN')
        result = await snapshot(conn, season, round_num)
        result.pop('english_title')
        result.pop('english_text')
        key = event_key(result)
        sent = await (await conn.execute(
            'SELECT 1 FROM telegram_delivery_batches WHERE event_key=?', (key,),
        )).fetchone()
        if sent:
            audience = await counts(conn, key)
        else:
            telegram, web = await recipients(conn, result)
            audience = {'telegram': len(telegram), 'web': len(web)}
        return {**result, 'recipients': audience, 'already_sent': bool(sent)}


async def send(season, round_num, fingerprint, actor_id):
    # Configuration-only button lookup: the HTTP handler never sends to Telegram.
    keyboard = await mini_app_button(None, '🏆 Таблица прогнозов', '/predictions',
                                     tab='leaderboard', season=season, round=round_num)
    keyboard = personal_buttons(season, round_num, keyboard)
    with bot_locale("en"):
        english_keyboard = await mini_app_button(None, bot_text('🏆 Таблица прогнозов'), '/predictions',
                                                 tab='leaderboard', season=season, round=round_num)
        english_keyboard = personal_buttons(season, round_num, english_keyboard)
    now = time.time()
    async with connection() as conn:
        await conn.execute('BEGIN IMMEDIATE')
        result = await snapshot(conn, season, round_num)
        if result['fingerprint'] != fingerprint:
            raise ValueError('Итоги изменились. Обновите предпросмотр перед отправкой.')
        key = event_key(result)
        sent = await (await conn.execute(
            'SELECT 1 FROM telegram_delivery_batches WHERE event_key=?', (key,),
        )).fetchone()
        if sent:
            return {'recipients': await counts(conn, key), 'already_sent': True}
        telegram, web = await recipients(conn, result)
        if not telegram and not web:
            raise ValueError('Нет доступных получателей в Telegram и вебе.')
        # Both channels and audit commit together into the existing durable queues.
        from app.services.notification_clicks import tracked_keyboard, tracked_url
        keyboard = await tracked_keyboard(conn, key, keyboard)
        web_url = await tracked_url(conn, key,
                                    f'/predictions?tab=leaderboard&season={season}&round={round_num}', 'web')
        await conn.execute('INSERT INTO telegram_delivery_batches VALUES(?,?,?,?,?)',
                           (key, result['text'], keyboard.model_dump_json(exclude_none=True), now + 7*86400, now))
        await store_english_text(conn, key, result['english_text'], english_keyboard)
        await conn.executemany(
            'INSERT INTO telegram_deliveries(event_key,telegram_id,timezone,updated) VALUES(?,?,?,?)',
            [(key, user['telegram_id'], user['timezone'] or 'Europe/Moscow', now) for user in telegram],
        )
        await conn.execute('INSERT INTO web_notification_events VALUES(?,?)', (key, now))
        english_body = html.unescape(re.sub(r'<[^>]*>', '', result['english_text']))
        for user, push in web:
            english = user['language'] == 'en'
            notification = await conn.execute(
                'INSERT INTO web_notifications(user_id,event_key,title,body,url,created_at) VALUES(?,?,?,?,?,?)',
                (user['id'], key, result['english_title'] if english else result['title'],
                 english_body if english else result['body'],
                 web_url, now),
            )
            if not push:
                continue
            await conn.execute(
                '''INSERT INTO web_push_outbox(notification_id,subscription_id,next_attempt)
                   SELECT ?,id,? FROM web_push_subscriptions WHERE user_id=?''',
                (notification.lastrowid, now, user['id']),
            )
        audience = {'telegram': len(telegram), 'web': len(web)}
        await conn.execute(
            'INSERT INTO admin_audit_log(actor_user_id,action,details_json,created_at) VALUES(?,?,?,?)',
            (actor_id, 'prediction_results.sent',
             json.dumps({'season': season, 'round': round_num, **audience}),
             datetime.now(timezone.utc).isoformat()),
        )
        await conn.commit()
        return {'recipients': audience, 'already_sent': False}
