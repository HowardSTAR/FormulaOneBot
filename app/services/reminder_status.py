"""Refresh delivered reminders in place; never send a second notification."""
import json
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramServerError
from aiogram.types import InlineKeyboardMarkup

from app.session_reminders import SESSION_BITS
from app.session_duration import SESSION_MINUTES
from app.utils.localized_text import bot_locale, bot_text

logger = logging.getLogger(__name__)
STATUS_KEYS = {
    'race': 'race_status', 'quali': 'qualifying_status',
    'sprint': 'sprint_status', 'sprint_quali': 'sprint_qualifying_status',
}
# The schedule contains starts, not live finish times. Conservative fallback
# windows are explicitly labelled as schedule-based in the message.


def utc_now():
    return datetime.now(timezone.utc)


def parse_utc(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def session_phase(event, kind, now):
    """Return (phase, estimated); explicit cancellation/live/finish wins."""
    status = str(event.get(STATUS_KEYS.get(kind, f'{kind}_status')) or '').lower().strip()
    if event.get('is_postponed') or status in {'postponed', 'delayed'}:
        return 'postponed', False
    if event.get('is_cancelled') or status in {'cancelled', 'canceled', 'abandoned'}:
        return 'cancelled', False
    start = parse_utc(event.get(f'{kind}_start_utc'))
    if not start or kind not in SESSION_MINUTES:
        return 'unknown', False
    if status in {'completed', 'results_ready', 'finished'}:
        return 'finished', False
    if status in {'live', 'running', 'in_progress', 'suspended', 'red_flag'}:
        return 'live', False
    if now < start:
        return 'before', False
    end = parse_utc(event.get(f'{kind}_end_utc'))
    if end and end > start:
        return ('finished' if now >= end else 'live'), False
    end = start + timedelta(minutes=SESSION_MINUTES[kind])
    return ('finished' if now >= end else 'live'), True


RESULT_RECEIPTS = {
    'race': ('race-results', 'race-photo:{stage}:%'),
    'sprint': ('sprint-results', 'classification:{stage}:20020:%'),
    'sprint_quali': ('sprint-quali-results', 'classification:{stage}:20010:%'),
    'quali': ('quali-results', 'classification:{stage}:20000:%'),
}


async def with_published_finish(event, season, now, *, conn=None):
    """Only override estimated live windows, never an explicit session status."""
    if event.get('is_testing') or not event.get('round'):
        return event
    live = [kind for kind in RESULT_RECEIPTS if session_phase(event, kind, now) == ('live', True)]
    if not live:
        return event
    if conn is None:
        from app.services.telegram_outbox import connection
        async with connection() as current:
            return await with_published_finish(event, season, now, conn=current)
    stage = f"{season}:{event['round']}"
    for kind in live:
        route, pattern = RESULT_RECEIPTS[kind]
        receipt = await (await conn.execute(
            """SELECT 1 FROM web_notification_events WHERE event_key=?
               UNION ALL SELECT 1 FROM telegram_deliveries WHERE event_key LIKE ? LIMIT 1""",
            (f"{stage}:{route}", pattern.format(stage=stage)),
        )).fetchone()
        if receipt:
            event = {**event, STATUS_KEYS[kind]: 'results_ready'}
    return event


def prediction_closing_status_text(event, kind, phase, estimated):
    import html
    name = bot_text('Спринт-квалификация') if kind == 'sprint_quali' else bot_text('Квалификация')
    title = bot_text({'live': '{{0}} идёт', 'finished': '{{0}} закончилась', 'cancelled': '{{0}} отменена'}[phase], name)
    if kind == "sprint_quali":
        from app.utils.localized_text import BOT_LANGUAGE
        closed = ("🔒 Sprint predictions are closed." if BOT_LANGUAGE.get() == 'en'
                  else "🔒 Приём прогнозов на спринт закрыт.")
    else:
        closed = bot_text('🔒 Приём прогнозов закрыт. Сохранённый прогноз можно посмотреть по кнопке ниже.')
    event_name = html.escape(str(event.get('event_name') or bot_text('Гран-при')))
    text = f"🏁 <b>{title}</b>\n\n{event_name}\n\n{closed}"
    if estimated:
        text += bot_text('\n\nСтатус квалификации — по расписанию.')
    return text


async def _queue_status_edits(event, season, kind, now, batch_size, *, prediction=False, revision=0):
    from app.services.telegram_outbox import connection
    from app.services.delivery_adapters import queue_actions, encode
    phase, _ = session_phase(event, kind, now)
    if revision and phase == 'before':
        phase = 'rescheduled'
    if phase not in {'live', 'finished', 'cancelled', 'postponed', 'rescheduled'}:
        return
    suffix = f'{phase}:v{revision}' if revision else phase
    if prediction:
        source = f"prediction:closing:{season}:{event['round']}"
        if kind == 'sprint_quali':
            source += ':sprint'
        predicate, params = '(d.event_key=? OR d.event_key LIKE ?)', [source, source+':v%']
        if kind == 'quali':
            opening = f"prediction:open:{season}:{event['round']}"
            predicate = f'({predicate} OR d.event_key=? OR d.event_key LIKE ?)'
            params.extend([opening, opening+':v%'])
        key_sql = "'prediction-state:' || d.event_key || ':' || d.telegram_id"
    else:
        prefix = f"reminder:{season}:{event['round']}:{kind}:"
        predicate, params = 'd.event_key>=? AND d.event_key<?', [prefix, prefix[:-1]+';']
        key_sql = "'reminder-state:' || d.event_key"
    if phase == 'rescheduled':
        if prediction:
            predicate += ' AND d.event_key NOT LIKE ?'
            params.append(f'%:v{revision}')
        else:
            predicate += ' AND instr(d.event_key,?)=0'
            params.append(f':v{revision}:')
    async with connection() as conn:
        rows = await (await conn.execute(
            'SELECT d.event_key,d.telegram_id,d.message_id,d.timezone,u.timezone AS user_timezone,u.language '
            'FROM telegram_deliveries d JOIN telegram_delivery_batches b USING(event_key) '
            'LEFT JOIN users u ON u.telegram_id=d.telegram_id '
            f"WHERE {predicate} AND d.status='sent' AND d.message_id IS NOT NULL "
            'AND b.created>=? AND (d.telegram_id<0 OR (u.id IS NOT NULL AND u.archived_at IS NULL)) '
            'AND NOT EXISTS (SELECT 1 FROM telegram_delivery_batches e '
            f"WHERE e.event_key={key_sql} || ':' || ?) "
            'ORDER BY d.updated,d.telegram_id LIMIT ?',
            (*params, (now-timedelta(days=4)).timestamp(), suffix, batch_size))).fetchall()
    for row in rows:
        tz_name = 'UTC' if row['telegram_id'] < 0 else row['user_timezone'] or row['timezone']
        metadata = {'source_key': row['event_key'], 'event': event, 'kind': kind,
                    'timezone': tz_name, 'for_group': row['telegram_id'] < 0,
                    'prediction_closing': prediction, 'revision': revision, 'phase': phase, 'language': row['language'] or 'ru'}
        action = {'method': 'edit_message_text', 'kwargs': encode({
            'message_id': row['message_id'], '_reminder': metadata})}
        key_base = (f"prediction-state:{row['event_key']}:{row['telegram_id']}" if prediction
                    else f"reminder-state:{row['event_key']}")
        await queue_actions(f'{key_base}:{suffix}', [action], [(row['telegram_id'], tz_name)],
                            (now+timedelta(days=1)).timestamp())


async def refresh_reminder_messages(*, now=None, batch_size=200):
    """Queue bounded, deduplicated edits for reminders with confirmed message IDs.

    Receipts are durable, so a restart still updates previously sent reminders.
    Delivery IDs also support reminders sent before this feature was installed.
    Failed/deleted messages never cause a replacement send.
    """
    from app.f1_data import get_season_schedule_short_async, get_testing_schedule_async
    from app.services.prediction_service import get_prediction_window
    from app.services.schedule_changes import observe, announce
    now = now or utc_now()
    seasons = {now.year, (now - timedelta(days=4)).year}
    for season in sorted(seasons):
        try:
            schedule = await get_season_schedule_short_async(season)
        except Exception:
            logger.exception('Reminder status schedule unavailable for season=%s', season)
            continue
        schedule = (schedule or []) + await get_testing_schedule_async(season)
        snapshots = await observe(season, schedule, now)
        for event in schedule:
            if not event.get('round') or (event.get('is_testing') and not event.get('testing_day')):
                continue
            event = await with_published_finish(event, season, now)
            _, deadline = get_prediction_window(event)
            for kind in SESSION_BITS:
                if event.get("is_testing") and kind != "race":
                    continue
                start = parse_utc(event.get(f'{kind}_start_utc'))
                snapshot = snapshots.get((event['round'], kind))
                phase, _ = session_phase(event, kind, now)
                revision = snapshot["revision"] if snapshot else 0
                if phase not in {"cancelled", "postponed"} and not revision and (not start or not now - timedelta(days=3) <= start <= now):
                    continue
                latest = event
                if not start and snapshot and snapshot["starts"] and phase == "cancelled":
                    latest = {**event, f"{kind}_start_utc": datetime.fromtimestamp(snapshot["starts"], timezone.utc).isoformat()}
                await _queue_status_edits(latest, season, kind, now, batch_size, revision=revision)
                if kind == 'sprint_quali' or (kind == 'quali' and (
                    phase in {'cancelled', 'postponed'} or (start and start == deadline)
                )):
                    await _queue_status_edits(latest, season, kind, now, batch_size, prediction=True, revision=revision)
        await announce(season, schedule, snapshots, now)



async def dispatch_reminder_edit(bot, row, kwargs):
    """Only edit the original delivered message; render again after queue delays."""
    from app.services.telegram_outbox import connection
    from app.utils.notifications import get_notification_text
    metadata = kwargs.get('_reminder') or {}
    source = metadata.get('source_key', '')
    prediction = metadata.get('prediction_closing', False)
    key_base = (f"prediction-state:{source}:{row['telegram_id']}" if prediction
                else f'reminder-state:{source}')
    source_prefix = ('prediction:closing:', 'prediction:open:') if prediction else 'reminder:'
    revision = metadata.get('revision', 0)
    requested_phase = metadata.get('phase', row['event_key'].rsplit(':', 1)[-1])
    suffix = f'{requested_phase}:v{revision}' if revision else requested_phase
    if not source.startswith(source_prefix) or requested_phase not in {'live', 'finished', 'cancelled', 'postponed', 'rescheduled'} or row['event_key'] != f'{key_base}:{suffix}':
        return 'failed', 'invalid_reminder_edit', None, 0
    message_id = kwargs.get('message_id')
    async with connection() as conn:
        receipt = await (await conn.execute(
            "SELECT d.message_id,b.keyboard FROM telegram_deliveries d JOIN telegram_delivery_batches b USING(event_key) "
            "WHERE d.event_key=? AND d.telegram_id=? AND d.status='sent'",
            (source, row['telegram_id']))).fetchone()
        if not receipt or not isinstance(message_id, int) or receipt['message_id'] != message_id:
            return 'cancelled', 'reminder_receipt_missing', None, 0
        original = receipt['keyboard']
        if prediction and metadata.get('language') == 'en':
            variant = await (await conn.execute(
                "SELECT payload FROM delivery_payloads WHERE event_key=?", (source,))).fetchone()
            if variant:
                original = json.loads(variant['payload']).get('english_keyboard') or original
        event, kind = metadata['event'], metadata['kind']
        source_parts = source.split(':')
        identity = (source_parts[2], source_parts[3], kind) if prediction else tuple(source_parts[1:4])
        current = await (await conn.execute(
            "SELECT revision,starts,cancelled FROM session_reminder_schedule WHERE season=? AND round=? AND kind=?", identity,
        )).fetchone()
        snapshot_start = parse_utc(event.get(f'{kind}_start_utc'))
        if current and (
            ((prediction or revision) and revision != current["revision"])
            or (current["cancelled"] and requested_phase != ("postponed" if current["cancelled"] == 2 else "cancelled"))
            or (snapshot_start and current["starts"] and abs(current["starts"] - snapshot_start.timestamp()) >= 1)
        ):
            return 'cancelled', 'reminder_edit_superseded', None, 0
        terminal = await (await conn.execute(
            "SELECT 1 FROM telegram_delivery_batches WHERE event_key IN (?,?) LIMIT 1",
            (f'{key_base}:finished' + (f':v{revision}' if revision else ''), f'{key_base}:cancelled' + (f':v{revision}' if revision else '')))).fetchone()
    if requested_phase == 'live' and terminal:
        return 'cancelled', 'reminder_edit_superseded', None, 0
    now = utc_now()
    if kind in RESULT_RECEIPTS and requested_phase == 'live':
        event = await with_published_finish(event, int(identity[0]), now)
        if session_phase(event, kind, now)[0] == 'finished':
            return 'cancelled', 'reminder_edit_superseded', None, 0
    start = parse_utc(event.get(f'{kind}_start_utc'))
    phase, estimated = session_phase(event, kind, now)
    if phase == 'unknown' or (phase == 'before' and requested_phase != 'rescheduled'):
        return 'cancelled', 'reminder_not_started', None, 0
    edit_kwargs = {}
    if prediction and phase in {'live', 'finished', 'cancelled'}:
        with bot_locale(metadata.get('language', 'ru')):
            text = prediction_closing_status_text(event, kind, phase, estimated)
            prediction_label = bot_text('🔮 Мой прогноз')
        if original:
            keyboard = InlineKeyboardMarkup.model_validate_json(original)
            for buttons in keyboard.inline_keyboard:
                for button in buttons:
                    if (button.callback_data or "").startswith("predict:") and kind != "sprint_quali":
                        button.text = "My prediction in chat" if metadata.get("language") == "en" else "Мой прогноз в боте"
                    # Both current and legacy keyboards link to the same form.
                    url = urlsplit(button.web_app.url if button.web_app else button.url or '')
                    if url.path.rstrip('/') == '/predictions' and parse_qs(url.query).get('tab', ['form']) == ['form']:
                        button.text = prediction_label
            edit_kwargs['reply_markup'] = keyboard
    else:
        text = get_notification_text(event, metadata['timezone'], (start-now).total_seconds()/60 if start else 0,
                                     event_kind=kind, for_group=metadata['for_group'],
                                     phase=phase, estimated=estimated, language=metadata.get('language', 'ru'))
        if phase == "before":
            title = "Start time updated" if metadata.get("language") == "en" else "Время старта изменилось"
            text = f"<b>{title}</b>\n\n{text}"
        if not event.get("is_testing") and metadata['for_group'] is False and phase in {"before", "cancelled", "postponed"}:
            from app.utils.mini_app_links import mini_app_button
            label = "Weekend schedule" if metadata.get("language") == "en" else "Расписание уик-энда"
            edit_kwargs['reply_markup'] = await mini_app_button(
                bot, label, "/race-details", season=identity[0], round=identity[1],
            )
    try:
        await bot.edit_message_text(chat_id=row['telegram_id'], message_id=message_id,
                                    text=text, parse_mode='HTML', **edit_kwargs)
    except TelegramBadRequest as exc:
        detail = str(exc.message).lower()
        if 'message is not modified' not in detail:
            if 'message to edit not found' in detail or "message can't be edited" in detail:
                return 'cancelled', 'reminder_not_editable', message_id, 0
            raise
    except (TelegramNetworkError, TelegramServerError, TimeoutError):
        # Repeating the same edit is safe, unlike repeating an ambiguous send.
        if row['attempts'] >= 7:
            return 'failed', 'reminder_edit_unavailable', message_id, 0
        return 'retry', 'reminder_edit_retry', message_id, now.timestamp()+min(30*2**row['attempts'], 1800)
    return 'sent', None, message_id, 0
