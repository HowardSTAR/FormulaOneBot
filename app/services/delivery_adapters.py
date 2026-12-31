"""Transport adapters for the shared persistent delivery state machine."""
import asyncio
import base64
import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from io import BytesIO

from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, InputMediaPhoto, InputMediaVideo
from aiogram.exceptions import TelegramBadRequest

_capture = ContextVar('notification_capture', default=None)
logger = logging.getLogger(__name__)


def encode(value):
    if isinstance(value, BytesIO):
        value = value.getvalue()
    if isinstance(value, BufferedInputFile):
        return {'_file': base64.b64encode(value.data).decode(), 'filename': value.filename}
    if isinstance(value, (bytes, bytearray)):
        return {'_file': base64.b64encode(value).decode(), 'filename': 'results.png'}
    if isinstance(value, (InputMediaPhoto, InputMediaVideo)):
        # Album type is a model default, but required to restore mixed albums.
        return encode({**value.model_dump(exclude_none=True, exclude_defaults=True), "type": value.type})
    if hasattr(value, 'model_dump'):
        return encode(value.model_dump(exclude_none=True, exclude_defaults=True))
    if isinstance(value, dict):
        return {k: encode(v) for k,v in value.items()}
    if isinstance(value, (list,tuple)):
        return [encode(v) for v in value]
    return value


def decode(value):
    if isinstance(value, dict):
        if '_file' in value:
            return BufferedInputFile(base64.b64decode(value['_file']), filename=value['filename'])
        return {k:decode(v) for k,v in value.items()}
    if isinstance(value,list):
        return [decode(v) for v in value]
    return value


@contextmanager
def capture():
    actions = []
    token = _capture.set(actions)
    try:
        yield actions
    finally:
        _capture.reset(token)


def captured(method, kwargs):
    actions = _capture.get()
    if actions is None:
        return False
    actions.append({'method': method, 'kwargs': encode(kwargs)})
    return True


async def queue_actions(key, actions, users, expires):
    from app.services.telegram_outbox import enqueue
    if not actions:
        raise ValueError('Empty notification')
    # Validate serializability before committing any recipients.
    json.dumps(actions)
    await enqueue(key, '', None, users, expires, payload={'actions': actions})


async def queued_message(bot, chat_id, text, *, delivery_key, expires=None, **kwargs):
    await queue_actions(f'{delivery_key}:{chat_id}', [{'method':'send_message', 'kwargs':encode({'text':text,**kwargs})}], [(chat_id,'Europe/Moscow')], expires or time.time()+86400)
    return True  # persisted, not delivered


async def queued_photo(bot, chat_id, photo, *, delivery_key, expires=None, body=None, recap_podium=None, **kwargs):
    actions = [{'method': 'send_photo', 'kwargs': encode({'photo': photo, **kwargs})}]
    if recap_podium:
        actions[0]['recap_podium'] = recap_podium
    if body:
        text_options = {key: value for key, value in kwargs.items() if key in {'parse_mode', 'disable_notification', 'message_thread_id', 'reply_markup'}}
        actions.append({'method': 'send_message', 'kwargs': encode({'text': body, **text_options})})
    await queue_actions(f'{delivery_key}:{chat_id}', actions, [(chat_id,'Europe/Moscow')], expires or time.time()+86400)
    return True


async def queued_illustrated_message(bot, chat_id, text, *, photos, delivery_key, expires=None, **kwargs):
    """Keep artwork and full text in one durable delivery, with text last.

    Albums have no inline keyboard and photo captions allow only 1024 chars.
    The final text retains the button and the editable reminder receipt.
    """
    if not photos:
        return await queued_message(bot, chat_id, text, delivery_key=delivery_key, expires=expires, **kwargs)
    media_options = {key: value for key, value in kwargs.items()
                     if key in {'disable_notification', 'message_thread_id', 'protect_content'}}
    # Only the final text should produce the reminder's notification sound.
    media_options['disable_notification'] = True
    media_options['_optional_media'] = True
    if len(photos) == 1:
        method, media = 'send_photo', {'photo': photos[0]}
    else:
        method, media = 'send_media_group', {'media': [{'type': 'photo', 'media': photo} for photo in photos]}
    actions = [
        {'method': method, 'kwargs': encode({**media, **media_options})},
        {'method': 'send_message', 'kwargs': encode({'text': text, **kwargs})},
    ]
    await queue_actions(f'{delivery_key}:{chat_id}', actions, [(chat_id, 'Europe/Moscow')], expires or time.time()+86400)
    return True


async def queued_rich_message(bot, chat_id, card, fallback_text, *, delivery_key, expires=None, recap_podium=None, **kwargs):
    # Rich blocks are a discriminated union: their default `type` values must
    # survive persistence. The generic legacy encoder omits model defaults.
    serialized_card = card.model_dump(exclude_none=True)
    await queue_actions(f'{delivery_key}:{chat_id}', [
        {'method': 'send_rich_message', 'kwargs': encode({'rich_message': serialized_card, '_fallback_text': fallback_text, **kwargs}),
         **({'recap_podium': recap_podium} if recap_podium else {})}
    ], [(chat_id, 'Europe/Moscow')], expires or time.time() + 86400)
    return True


def _reuse_review_photos(action, message):
    """Replace uploads with the same bot's confirmed file IDs for the rest of the batch."""
    blocks = getattr(getattr(message, "rich_message", None), "blocks", None)
    if not isinstance(blocks, list):
        return False
    sizes = [block.photo for block in blocks if block.type == "photo"]
    kwargs = action["kwargs"]
    photos = [block["photo"] for block in kwargs["rich_message"]["blocks"] if block["type"] == "photo"]
    if not photos or len(photos) != len(sizes) or not all(sizes) or isinstance(photos[0]["media"], str):
        return False
    file_ids = [max(options, key=lambda p: p.width * p.height).file_id for options in sizes]
    for photo, file_id in zip(photos, file_ids):
        photo["media"] = file_id
    fallback = kwargs["_fallback_actions"][0]
    if fallback["method"] == "send_photo":
        fallback["kwargs"]["photo"] = file_ids[0]
    else:
        for photo, file_id in zip(fallback["kwargs"]["media"], file_ids):
            photo["media"] = file_id
    return True


async def dispatch(bot, row, *, payload=None):
    if payload is None:
        payload = json.loads(row['payload'])
    if row['channel'] == 'webpush':
        return await dispatch_push(row, payload)
    from app.services.telegram_outbox import connection, unreachable_recipient
    from app.utils.safe_send import _apply_sound_preference
    from app.utils.notifications import GROUP_TIMEZONE, is_quiet_hours
    from app.session_reminders import session_enabled, reminder_enabled
    key = row['event_key']
    if key.startswith('race-recap:'):
        return 'cancelled', 'legacy_duplicate_race_results', None, 0
    async with connection() as conn:
        progress = await (await conn.execute('SELECT step FROM delivery_progress WHERE event_key=? AND recipient=?', (row['event_key'],row['telegram_id']))).fetchone()
        owner = await (await conn.execute('SELECT id,language,notification_channel,notification_topics,timezone,reminder_sessions,role,notify_before,notify_before_mask,race_recap_enabled FROM users WHERE telegram_id=? AND archived_at IS NULL',(row['telegram_id'],))).fetchone()
    if row['event_key'].startswith('reminder:') and row['telegram_id'] > 0:
        parts = row['event_key'].split(':')
        if not owner or len(parts) < 5 or not session_enabled(owner['reminder_sessions'],parts[3]) or not reminder_enabled(owner['notify_before_mask'], owner['notify_before'], row['event_key']):
            return 'cancelled','preference_changed',None,0
    step = progress[0] if progress else 0
    actions = payload['actions']
    if owner and owner['language'] == 'en' and payload.get('english_actions'):
        actions = payload['english_actions']
    action = actions[step]
    kwargs = decode(action['kwargs'])
    optional_media = kwargs.pop('_optional_media', False)
    if action['method'] == 'edit_message_text' and not key.startswith('race-recap-edit:'):
        from app.services.reminder_status import dispatch_reminder_edit
        return await dispatch_reminder_edit(bot, row, kwargs)
    if action['method'] in {'edit_message_caption', 'edit_message_text'}:
        if not owner or not owner['race_recap_enabled']:
            return 'cancelled', 'preference_changed', None, 0
        if isinstance(kwargs.get('reply_markup'), dict):
            kwargs['reply_markup'] = InlineKeyboardMarkup.model_validate(kwargs['reply_markup'])
        if 'rich_message' in kwargs:
            from aiogram.types import InputRichMessage
            kwargs['rich_message'] = InputRichMessage.model_validate(kwargs['rich_message'])
        result = await getattr(bot, action['method'])(chat_id=row['telegram_id'], **kwargs)
        return 'sent', None, result.message_id, 0
    timezone_name = owner['timezone'] if owner else row['timezone']
    if row['telegram_id'] < 0:
        timezone_name = GROUP_TIMEZONE
    kwargs['disable_notification'] = bool(kwargs.get('disable_notification')) or is_quiet_hours(timezone_name)
    if isinstance(kwargs.get('reply_markup'),dict):
        kwargs['reply_markup'] = InlineKeyboardMarkup.model_validate(kwargs['reply_markup'])
    deadline = kwargs.pop('_forecast_deadline', None)
    if deadline and owner:
        from app.services.companion import delivery_allowed
        from app.services.session_alerts import closing_key, forecast_note
        from app.utils.mini_app_links import mini_app_button, with_prediction_chat
        season, round_num = deadline
        kind = key.split(":")[3]
        async with connection() as conn:
            show_forecast = await delivery_allowed(conn, owner, closing_key(season, round_num, kind), "telegram")
        if show_forecast:
            english = owner["language"] == "en"
            button = await mini_app_button(bot, "Make a prediction" if english else "Сделать прогноз", "/predictions", tab="form")
            button = with_prediction_chat(button, season, round_num, english)
            if button:
                existing = kwargs.get('reply_markup')
                kwargs['reply_markup'] = InlineKeyboardMarkup(
                    inline_keyboard=[*(existing.inline_keyboard if existing else []), *button.inline_keyboard],
                )
            kwargs["text"] += "\n\n" + forecast_note(owner["language"], kind)
    if action['method'] == 'send_media_group':
        models = {"photo": InputMediaPhoto, "video": InputMediaVideo}
        kwargs["media"] = [models[item.get("type", "photo")].model_validate(item) for item in kwargs["media"]]
    if action['method'] not in {'send_message','send_photo','send_video','send_media_group','send_rich_message'}:
        return 'failed','unsupported_method',None,0
    await _apply_sound_preference(row['telegram_id'],kwargs)
    if action['method'] == 'send_rich_message':
        from aiogram.types import InputRichMessage
        from app.utils.telegram_presentation import feature_rejected, rich_enabled, fallback_actions
        fallback = kwargs.pop('_fallback_text')
        custom_fallback = kwargs.pop('_fallback_actions', None)
        card = InputRichMessage.model_validate(kwargs.pop('rich_message'))
        rejected = not rich_enabled()
        if not rejected:
            try:
                result = await bot.send_rich_message(chat_id=row['telegram_id'], rich_message=card, **kwargs)
            except TelegramBadRequest as exc:
                if not feature_rejected(exc):
                    raise
                rejected = True
        if rejected:
            replacement = encode(custom_fallback or fallback_actions(card, fallback, kwargs))
            if action.get('recap_podium'):
                replacement[-1]['recap_podium'] = action['recap_podium']
            actions[step:step + 1] = replacement
            async with connection() as conn:
                await conn.execute('UPDATE delivery_payloads SET payload=? WHERE event_key=?', (json.dumps(payload), row['event_key']))
                await conn.commit()
            return 'retry', None, None, 0
    else:
        try:
            result = await getattr(bot,action['method'])(chat_id=row['telegram_id'], **kwargs)
        except TelegramBadRequest as exc:
            if not optional_media or unreachable_recipient(exc) or action['method'] not in {'send_photo', 'send_media_group'}:
                raise
            # A definite media rejection must not discard the reminder text.
            from app.services.error_alerts import redact
            logger.warning('Optional reminder artwork rejected for %s; continuing with text: %s',
                           row['event_key'], redact(str(exc.message))[:300])
            result = None
    message = result[0] if isinstance(result,list) else result
    message_id = message.message_id if message is not None and isinstance(message.message_id,int) else None
    async with connection() as conn:
        if (key.startswith('season-summary:') and action['method'] == 'send_rich_message'
                and _reuse_review_photos(action, message)):
            await conn.execute('UPDATE delivery_payloads SET payload=? WHERE event_key=?',
                               (json.dumps(payload), key))
        await conn.execute('INSERT INTO delivery_progress VALUES(?,?,?) ON CONFLICT(event_key,recipient) DO UPDATE SET step=excluded.step', (row['event_key'],row['telegram_id'],step+1))
        await conn.commit()
    return ('sent' if step+1 == len(actions) else 'retry'),None,message_id,0


def _push_error(name, exc):
    """Keep provider diagnostics without storing request headers or subscription URLs."""
    from app.services.error_alerts import redact
    response = exc.response
    if response is None:
        detail = getattr(exc, 'message', '') or str(exc)
    else:
        body = getattr(response, 'text', '') or ''
        try:
            data = json.loads(body)
        except (ValueError, TypeError):
            data = {}
        if isinstance(data, dict):
            fields = [data.get(k) for k in ('reason', 'error', 'message', 'detail', 'errno')]
            reason = ' '.join(str(v) for v in fields if isinstance(v, (str, int)))
        else:
            reason = ''
        if not reason and body and not body.lstrip().startswith(('{', '[', '<')):
            reason = body
        detail = f"HTTP {response.status_code} {reason or getattr(response, 'reason', '')}"
    return f"{name}: {redact(' '.join(str(detail).split()))[:300]}"


async def dispatch_push(row, payload):
    from app.services.telegram_outbox import connection
    from app.services.web_notifications import validate_subscription, push_credentials, subscription_key
    from app.services.schedule_changes import current_delivery
    from app.session_reminders import session_enabled, reminder_enabled
    async with connection() as conn:
        sub = await (await conn.execute('SELECT s.subscription,s.user_id,s.created_at,u.id,u.role,u.reminder_sessions,u.notify_before,u.notify_before_mask,u.notification_channel,u.notification_topics,u.results_spoiler,u.language FROM web_push_subscriptions s JOIN users u ON u.id=s.user_id WHERE s.id=? AND u.archived_at IS NULL', (row['telegram_id'],))).fetchone()
        from app.services.companion import delivery_allowed, topic_for
        if not await current_delivery(conn, payload['event_key'], payload.get('session_expires')):
            return 'cancelled', 'schedule_changed', None, 0
        if sub and not await delivery_allowed(conn, sub, payload['event_key'], 'web'):
            return 'cancelled', 'preference_changed', None, 0
        if sub and payload['event_key'].startswith('weekly-overtake:'):
            from app.services.weekly_race_overtakes import active_event
            event = await active_event(conn, int(payload['event_key'].split(':')[1]))
            if not event or event['user_id'] != sub['user_id']:
                return 'cancelled', 'weekly_record_reclaimed', None, 0
        if sub and payload['event_key'].startswith('reminder:') and 'data' in payload:
            from app.services.session_alerts import closing_key, without_forecast_note
            _, season, round_num, kind, *_ = payload['event_key'].split(":")
            body = payload['data']['body']
            session_only = without_forecast_note(body)
            if body != session_only:
                closing = closing_key(season, round_num, kind)
                if await delivery_allowed(conn, sub, closing, "web"):
                    payload['data']['prediction_url'] = '/predictions?tab=form'
                    payload['data']['prediction_label'] = "Make a prediction" if sub['language'] == "en" else "Сделать прогноз"
                else:
                    payload['data']['body'] = session_only
    if not sub:
        return 'cancelled','subscription_removed',None,0
    if payload.get('subscription_key') != subscription_key(sub):
        return 'cancelled', 'subscription_changed', None, 0
    key = payload['event_key']
    if key.startswith('admin-error:') and sub['role'] not in {'admin','superadmin'}:
        return 'cancelled','role_changed',None,0
    if key.startswith('reminder:') and (len(key.split(':')) < 5 or not session_enabled(sub['reminder_sessions'], key.split(':')[3]) or not reminder_enabled(sub['notify_before_mask'], sub['notify_before'], key)):
        return 'cancelled','preference_changed',None,0
    credentials = push_credentials()
    if not credentials:
        return 'retry','push_not_configured',None,time.time()+300
    private, public, subject = credentials
    from pywebpush import webpush, WebPushException
    from py_vapid import Vapid
    try:
        if sub['results_spoiler'] and topic_for(key) in (1, 16):
            payload['data']['body'] = "Results are available in the app." if sub['language'] == "en" else "Итоги доступны в приложении."
        subscription = json.loads(sub['subscription'])
        if subscription.pop('application_server_key', public) != public:
            return 'blocked', 'subscription_key_changed', None, 0
        validate_subscription(subscription)
        await asyncio.to_thread(webpush, subscription_info=subscription,
            data=json.dumps(payload['data'],ensure_ascii=False), vapid_private_key=Vapid(private_key=private),
            vapid_claims={'sub':subject},ttl=max(0,min(3600,int(row['expires']-time.time()))),timeout=15)
        return 'sent',None,None,0
    except WebPushException as exc:
        code = exc.response.status_code if exc.response is not None else None
        mismatch = code == 400 and 'VapidPkHashMismatch' in (getattr(exc.response, 'text', '') or '')
        if code in {404,410} or mismatch:
            async with connection() as conn:
                await conn.execute('DELETE FROM web_push_subscriptions WHERE id=? AND user_id=? AND created_at=? AND subscription=?',
                                   (row['telegram_id'],sub['user_id'],sub['created_at'],sub['subscription']))
                await conn.commit()
            reason = 'subscription_key_mismatch' if mismatch else 'subscription_expired'
            return 'blocked', _push_error(reason, exc), None, 0
        if code == 429:
            try:
                delay = max(60,float(exc.response.headers.get('Retry-After',60)))
            except (TypeError,ValueError):
                delay = 60
            return ('retry' if row['attempts'] < 7 else 'failed'),_push_error('push_rate_limited', exc),None,time.time()+delay
        return ('failed' if code and 400 <= code < 500 else 'unknown'),_push_error('push_request_failed', exc),None,0
    except ValueError:
        return 'failed','invalid_subscription',None,0
