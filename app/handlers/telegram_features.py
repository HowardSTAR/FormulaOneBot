"""Private group views and cancellation. No mutations or public personal fallback."""
from app.utils.localized_text import bot_text
import asyncio
import re

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, EphemeralMessageParameters, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.db import db
from app.services.prediction_service import get_personal_prediction_review
from app.services.prediction_social import personal_league_summaries
from app.utils.activity_status import stop_activity
from app.utils.safe_send import safe_answer_callback
from app.utils.telegram_presentation import leagues_card, review_card, send_card
from app.utils.mini_app_links import mini_app_button

router = Router(name="telegram_features")


@router.callback_query(F.data.startswith("activity:stop:"))
async def cancel_activity(callback: CallbackQuery):
    stopped = stop_activity(callback.bot.id, callback)
    await safe_answer_callback(callback, bot_text("Останавливаю загрузку…") if stopped else bot_text("Загрузка уже завершена."))


async def linked_user_id(telegram_id):
    if not db.conn:
        await db.connect()
    row = await (await db.conn.execute(
        "SELECT id FROM users WHERE telegram_id=? AND archived_at IS NULL", (telegram_id,)
    )).fetchone()
    return row["id"] if row else None


@router.callback_query(F.data.startswith("personal:"))
async def personal_view(callback: CallbackQuery):
    match = re.fullmatch(r"personal:(review|leagues):(\d{4}):(\d{1,2})(?::(\d{1,6}))?", callback.data or "")
    if not match or not isinstance(callback.message, Message) or callback.message.chat.type not in {"private", "group", "supergroup"}:
        await safe_answer_callback(callback, bot_text("Откройте итоги этапа снова."))
        return
    kind, season, round_num = match.group(1), int(match.group(2)), int(match.group(3))
    if (not 1950 <= season <= 2100 or not 1 <= round_num <= 30 or callback.from_user.is_bot
            or (kind != 'leagues' and match.group(4) is not None)):
        await safe_answer_callback(callback, bot_text("Некорректный этап."))
        return
    private = callback.message.chat.type == "private"
    if private and callback.message.chat.id != callback.from_user.id:
        return
    # Callback-triggered ephemeral replies have a 15-second Telegram deadline.
    # Fail closed: never fall back to a public message containing personal data.
    ephemeral = None if private else EphemeralMessageParameters(
        receiver_user_id=callback.from_user.id, callback_query_id=callback.id,
        replace_callback_query_message=not bool(callback.message.ephemeral_message_id),
    )
    kwargs = {"protect_content": True, "ephemeral_message_parameters": ephemeral,
              "message_thread_id": callback.message.message_thread_id, "request_timeout": 3}
    try:
        # Include the callback acknowledgement in the deadline, not just loading.
        async with asyncio.timeout(12):
            await safe_answer_callback(callback, request_timeout=2)
            uid = await linked_user_id(callback.from_user.id)
            from app.services.notification_clicks import record_callback
            await record_callback(callback, kind, uid)
            text, card = bot_text('Сначала войдите в F1Hub через Telegram и сохраните прогноз.'), None
            if uid is not None and kind == "review":
                review = await get_personal_prediction_review(uid, season, round_num)
                if review:
                    card, text = review_card(review)
                else:
                    text = bot_text("У вас нет сохранённого прогноза на этот этап.")
            elif uid is not None:
                view = await personal_league_summaries(uid, season, int(match.group(4) or 0))
                card, text = leagues_card(view, uid)
                rows = []
                for league in view['leagues']:
                    supporter = league['id'] == 'supporters'
                    keyboard = await mini_app_button(
                        callback.bot, bot_text('🏆 {{0}} · Полная таблица', f"{league['name'][:70]}"),
                        '/profile' if supporter else '/predictions',
                        **({'league': 'supporters', 'season': league['season']} if supporter else
                           {'tab': 'leagues', 'league': league['id'], 'season': league['season']}),
                    )
                    if keyboard:
                        rows.extend([
                            [button.model_copy(update={'url': button.web_app.url, 'web_app': None})
                             if not private and button.web_app else button for button in row]
                            for row in keyboard.inline_keyboard
                        ])
                navigation = []
                for offset, label in ((-1, bot_text('← Назад')), (1, bot_text('Далее →'))):
                    page = view['page'] + offset
                    if 0 <= page < view['pages']:
                        navigation.append(InlineKeyboardButton(
                            text=label, callback_data=f'personal:leagues:{season}:{round_num}:{page}'))
                if navigation:
                    rows.append(navigation)
                if rows:
                    kwargs['reply_markup'] = InlineKeyboardMarkup(inline_keyboard=rows)
            if card:
                await send_card(callback.bot, callback.message.chat.id, card, text, **kwargs)
            else:
                await callback.bot.send_message(chat_id=callback.message.chat.id, text=text, parse_mode="HTML", **kwargs)
    except (TimeoutError, TelegramAPIError):
        await safe_answer_callback(callback, bot_text("Не удалось открыть личный ответ. Попробуйте в личном чате с ботом."), show_alert=True, request_timeout=2)
