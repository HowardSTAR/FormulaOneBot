from html import escape

from aiogram import Router, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.db import get_user_settings, update_user_setting, toggle_notification_interval
from app.db import db
from app.utils.bot_dialogs import open_privately
from app.utils.bot_language import telegram_language
from app.utils.bot_timezones import LABELS, REGIONS, get_tz_keyboard
from app.session_reminders import SESSION_OPTIONS
from app.services.companion import CHANNELS
from app.services.session_alerts import SESSION_LABELS, next_alert, quiet_at, upcoming_for_settings
from app.utils.time_tools import format_race_time
from app.utils.mini_app_links import mini_app_button
from app.utils.safe_send import safe_answer_callback

settings_router = Router()
settings_router.callback_query.filter(F.message.chat.type == "private")


class SettingsSG(StatesGroup):
    main_menu = State()
    choosing_timezone = State()
    choosing_notify = State()
    choosing_sessions = State()


NOTIFY_OPTIONS = {
    "15 минут": 15,
    "30 минут": 30,
    "1 час": 60,
    "2 часа": 120,
    "24 часа": 1440
}


def format_notify_time(minutes: int) -> str:
    """Умное форматирование минут в часы и минуты"""
    if minutes < 60:
        return f"{minutes} минут"
    elif minutes == 60:
        return "1 час"
    elif minutes == 120:
        return "2 часа"
    elif minutes == 1440:
        return "24 часа"
    return f"{minutes} мин."


CHANNEL_LABELS = {key: (ru, en) for key, ru, en in CHANNELS}
DEFAULT_CHANNELS = ("Подключённые каналы", "Connected channels")


def delivery_summary(settings, english):
    channel = CHANNEL_LABELS.get(settings.get("notification_channel"), DEFAULT_CHANNELS)
    intervals = ", ".join(map(str, settings.get("notify_before_minutes", []))) if settings.get("reminder_sessions") else ""
    lead = "reminders off" if english else "напоминания выключены"
    if intervals:
        lead = f"{intervals} min before" if english else f"за {intervals} мин"
    enabled = settings.get("notifications_enabled")
    sound = ("Telegram sound on" if enabled else "Telegram silent") if english else (
        "Telegram со звуком" if enabled else "Telegram без звука")
    return " · ".join((channel[int(english)], lead, sound))


def saved_summary(settings, english):
    return ("✓ Saved · " if english else "✓ Сохранено · ") + delivery_summary(settings, english)


async def _show_main_settings(message_or_callback, state: FSMContext, user_id: int, is_edit: bool = False,
                              *, saved: bool = False):
    user_settings = await get_user_settings(user_id)
    tz = user_settings.get("timezone") or "Europe/Moscow"
    intervals = user_settings["notify_before_minutes"]
    notifications_enabled = user_settings.get("notifications_enabled", False)
    results_spoiler = user_settings.get("results_spoiler", False)
    channel = user_settings.get("notification_channel")
    delivery = CHANNEL_LABELS.get(channel, DEFAULT_CHANNELS)
    english = await telegram_language(user_id) == "en"
    tz_label = LABELS.get(tz, (tz, tz))[int(english)]

    heading = "TurboTears settings" if english else "Настройки TurboTears"
    summary = saved_summary(user_settings, english) if saved else delivery_summary(user_settings, english)
    quiet = ("Telegram is silent from 21:00 to 10:00 local time." if english else
             "С 21:00 до 10:00 по местному времени Telegram присылает уведомления без звука.")
    text = f"⚙️ <b>{heading}</b>\n{summary}\n🌍 {escape(tz_label)}\n<i>{quiet}</i>"
    kb = InlineKeyboardBuilder()
    kb.button(text="⏰ Reminder intervals" if english else "⏰ Время напоминаний", callback_data="change_notify")
    kb.button(text="🏁 Select sessions" if english else "🏁 Выбрать сессии", callback_data="change_sessions")
    kb.button(text="Topics and delivery" if english else "Категории и доставка", callback_data="companion:settings")
    sound = ("🔔 Sound on" if notifications_enabled else "🔕 Silent") if english else (
        "🔔 Со звуком" if notifications_enabled else "🔕 Без звука")
    results = ("Spoilers on" if results_spoiler else "Show results") if english else (
        "Спойлер включён" if results_spoiler else "Итоги видны сразу")
    kb.button(text=sound, callback_data="toggle_notifications")
    kb.button(text=results, callback_data="toggle_results_spoiler")
    kb.button(text="🌍 Time zone" if english else "🌍 Часовой пояс", callback_data="change_tz")
    kb.button(text="Language / Язык" if english else "Язык / Language", callback_data="language:open")
    kb.button(text="❌ Close" if english else "❌ Закрыть", callback_data="close_settings")
    kb.adjust(1, 1, 1, 2, 2, 1)
    if intervals and user_settings.get("reminder_sessions"):
        try:
            now, schedule = await upcoming_for_settings()
            upcoming = next_alert(schedule, user_settings["reminder_sessions"], intervals, now)
        except Exception:
            upcoming = None
            line = "The reminder schedule is unavailable." if english else "Расписание напоминаний временно недоступно."
        else:
            line = "There are no upcoming reminders." if english else "Ближайших напоминаний пока нет."
        if upcoming:
            due, start, kind, event = upcoming
            session = SESSION_LABELS[kind][int(english)]
            title = "Next reminder" if english else "Ближайшее напоминание"
            start_label, due_label = ("Starts", "Reminder") if english else ("Старт", "Напомним")
            line = (f"<b>{title}</b>\n{session} · {escape(str(event.get('event_name') or 'Grand Prix'))}"
                    f"\n{start_label} {escape(format_race_time(start.isoformat(), tz))}\n{due_label} {escape(format_race_time(due.isoformat(), tz))}")
            if channel in (None, "telegram"):
                audible = notifications_enabled and not quiet_at(due, tz)
                delivery_label = ("with sound" if audible else "silent") if english else ("со звуком" if audible else "без звука")
                line += f" · Telegram · {delivery_label}"
            else:
                line += f" · {delivery[int(english)]}"
        text += f"\n\n{line}"

    keyboard = kb.as_markup()
    if channel == "web":
        push = await mini_app_button(message_or_callback.bot, "Enable device push" if english else "Включить push на устройстве", "/notifications")
        if push:
            keyboard.inline_keyboard.insert(0, push.inline_keyboard[0])

    if is_edit and isinstance(message_or_callback, types.CallbackQuery):
        try:
            await message_or_callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                await message_or_callback.message.answer(text, reply_markup=keyboard, parse_mode="HTML")
    else:
        await message_or_callback.answer(text, reply_markup=keyboard, parse_mode="HTML")

    await state.set_state(SettingsSG.main_menu)


def get_notify_keyboard(current_val: int | list[int], language: str = "ru"):
    selected = {current_val} if isinstance(current_val, int) else set(current_val)
    kb = InlineKeyboardBuilder()
    for label, val in NOTIFY_OPTIONS.items():
        mark = "✅ " if val in selected else ""
        display = f"{val} min" if language == "en" else label
        kb.button(text=f"{mark}{display}", callback_data=f"set_not:{val}", style="success" if val in selected else None)
    kb.button(text="Select sessions" if language == "en" else "Выбрать сессии", callback_data="change_sessions")
    kb.button(text="Done" if language == "en" else "Готово", callback_data="back_to_settings", style="primary")
    kb.adjust(2)
    return kb.as_markup()


async def show_notify_settings(callback, state, *, saved=False):
    settings = await get_user_settings(callback.from_user.id)
    selected = settings["notify_before_minutes"]
    language = await telegram_language(callback.from_user.id) or "ru"
    summary = ", ".join(format_notify_time(value) for value in selected) if selected else "напоминания о старте выключены"
    text = (
        "⏰ <b>Когда напоминать о выбранных сессиях?</b>\n\n"
        "Можно выбрать несколько интервалов. Нажмите ещё раз, чтобы снять отметку. Изменения сохраняются сразу.\n\n"
        f"Выбрано: {summary}."
    )
    if language == "en":
        summary = ", ".join(f"{value} min" for value in selected) if selected else "reminders are off"
        text = (
            "⏰ <b>How early should we remind you?</b>\n\n"
            "Choose one or more intervals. Tap again to deselect. Changes are saved immediately.\n\n"
            f"Selected: {summary}."
        )
    if not settings.get("reminder_sessions"):
        text += ("\nSelect at least one session to receive reminders." if language == "en" else
                 "\nЧтобы получать напоминания, выберите хотя бы одну сессию.")
    if saved:
        text = saved_summary(settings, language == "en") + "\n\n" + text
    await callback.message.edit_text(text, reply_markup=get_notify_keyboard(selected, language), parse_mode="HTML")
    await state.set_state(SettingsSG.choosing_notify)


@settings_router.callback_query(F.data == "companion:settings", SettingsSG.main_menu)
async def choose_delivery(callback: types.CallbackQuery, state: FSMContext):
    from app.handlers.companion import open_alert_settings
    await safe_answer_callback(callback)
    await open_alert_settings(callback, state)


async def show_session_settings(callback, state, *, saved=False):
    settings = await get_user_settings(callback.from_user.id)
    mask = settings["reminder_sessions"]
    english = await telegram_language(callback.from_user.id) == "en"
    labels = {1: "Free practice", 2: "Qualifying", 4: "Race", 8: "Sprint Qualifying", 16: "Sprint"}
    kb = InlineKeyboardBuilder()
    for bit, label in SESSION_OPTIONS:
        if english:
            label = labels[bit]
        kb.button(text=f"{'✅' if mask & bit else '⬜'} {label}", callback_data=f"session_toggle:{bit}", style="success" if mask & bit else None)
    recap_enabled = settings.get("race_recap_enabled", False)
    recap_label = "Recap in the results card" if english else "Разбор в карточке итогов"
    kb.button(text=f"{'✅' if recap_enabled else '⬜'} {recap_label}", callback_data="race_recap_toggle",
              style="success" if recap_enabled else None)
    kb.button(text="Change lead time" if english else "Изменить время", callback_data="change_notify")
    kb.button(text="« Back" if english else "« Назад", callback_data="back_to_settings")
    kb.adjust(1)
    text = (
        "🏁 Напоминания о сессиях\n\nВыберите нужные сессии. Изменения сохраняются сразу и действуют в боте и на сайте.\n"
        "Включите разбор, чтобы добавить главные моменты в сообщение с итогами."
    )
    if english:
        text = (
            "🏁 Session reminders\n\n"
            "Choose the sessions you want reminders for. Changes are saved immediately and apply to the bot and the website.\n"
            "Turn on the recap to add highlights to the results message."
        )
    if not settings.get("notify_before_minutes"):
        text += ("\nSet a lead time to receive reminders." if english else
                 "\nЧтобы получать напоминания, выберите время до старта.")
    if saved:
        text = saved_summary(settings, english) + "\n\n" + text
    await callback.message.edit_text(text, reply_markup=kb.as_markup())
    await state.set_state(SettingsSG.choosing_sessions)


@settings_router.callback_query(F.data.regexp(r"^reminders:[0-9]{4}_[0-9]{1,2}$"))
async def edit_race_reminders(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    current = await get_user_settings(callback.from_user.id)
    if current.get("reminder_sessions"):
        await show_notify_settings(callback, state)
    else:
        await show_session_settings(callback, state)


@settings_router.callback_query(F.data == "change_sessions", SettingsSG.choosing_notify)
@settings_router.callback_query(F.data == "change_sessions", SettingsSG.main_menu)
async def cb_change_sessions(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    await show_session_settings(callback, state)


@settings_router.callback_query(F.data.startswith("session_toggle:"), SettingsSG.choosing_sessions)
async def cb_toggle_session(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    value = callback.data.split(":", 1)[1]
    if value not in {str(bit) for bit, _ in SESSION_OPTIONS}:
        return
    bit = int(value)
    async with db.transaction() as conn:
        await conn.execute("UPDATE users SET reminder_sessions=(reminder_sessions | ?) - (reminder_sessions & ?) WHERE telegram_id=?",
                              (bit, bit, callback.from_user.id))
    await show_session_settings(callback, state, saved=True)


@settings_router.callback_query(F.data == "race_recap_toggle", SettingsSG.choosing_sessions)
async def cb_toggle_race_recap(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    async with db.transaction() as conn:
        await conn.execute("UPDATE users SET race_recap_enabled=1-race_recap_enabled WHERE telegram_id=?",
                              (callback.from_user.id,))
    await show_session_settings(callback, state, saved=True)


@settings_router.message(F.text.in_({"⚙️ Настройки", "⚙️ Settings"}))
@settings_router.message(Command("settings"))
async def cmd_settings(message: Message, state: FSMContext):
    if message.chat.type != "private":
        return await open_privately(message, "settings")
    await state.clear()
    await _show_main_settings(message, state, message.from_user.id, is_edit=False)


@settings_router.callback_query(F.data.startswith("settings_race_"))
async def cb_settings_from_race(callback: types.CallbackQuery, state: FSMContext):
    """
    Вход в настройки из карточки ближайшего этапа.
    """
    await safe_answer_callback(callback)
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True)


@settings_router.callback_query(F.data == "toggle_notifications", SettingsSG.main_menu)
async def cb_toggle_notifications(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    current = await get_user_settings(callback.from_user.id)
    await update_user_setting(callback.from_user.id, "notifications_enabled", int(not current.get("notifications_enabled")))
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True, saved=True)


@settings_router.callback_query(F.data == "toggle_results_spoiler", SettingsSG.main_menu)
async def cb_toggle_results_spoiler(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    current = await get_user_settings(callback.from_user.id)
    await update_user_setting(callback.from_user.id, "results_spoiler", int(not current.get("results_spoiler", False)))
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True, saved=True)


@settings_router.callback_query(F.data == "change_tz", SettingsSG.main_menu)
@settings_router.callback_query(F.data.startswith("zones:"), SettingsSG.choosing_timezone)
async def cb_change_tz(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    region = callback.data.partition(":")[2] or "europe"
    if region not in REGIONS:
        return
    language = await telegram_language(callback.from_user.id) or "ru"
    english = language == "en"
    label = REGIONS[region][int(english)]
    hint = ("Choose a city for automatic daylight saving adjustments, or use a fixed UTC offset."
            if english else "Выберите город, чтобы учитывать летнее время, или задайте фиксированное смещение UTC.")
    await callback.message.edit_text(f"🌍 <b>{label}</b>\n{hint}", reply_markup=get_tz_keyboard(language, region),
                                     parse_mode="HTML")
    await state.set_state(SettingsSG.choosing_timezone)


@settings_router.callback_query(F.data.startswith("set_tz:"), SettingsSG.choosing_timezone)
async def cb_set_tz(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    new_tz = callback.data.split(":", 1)[1]
    if new_tz not in LABELS:
        return
    await update_user_setting(callback.from_user.id, "timezone", new_tz)
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True, saved=True)


@settings_router.callback_query(F.data == "change_notify", SettingsSG.choosing_sessions)
@settings_router.callback_query(F.data == "change_notify", SettingsSG.main_menu)
async def cb_change_notify(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    await show_notify_settings(callback, state)


@settings_router.callback_query(F.data.startswith("set_not:"), SettingsSG.choosing_notify)
async def cb_set_notify(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    value = callback.data.split(":", 1)[1]
    if value not in {str(minutes) for minutes in NOTIFY_OPTIONS.values()}:
        return
    await toggle_notification_interval(callback.from_user.id, int(value))
    await show_notify_settings(callback, state, saved=True)


@settings_router.callback_query(F.data == "back_to_settings")
async def cb_back(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True)


@settings_router.callback_query(F.data == "close_settings")
async def cb_close(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    if await state.get_state() in SettingsSG.__all_states_names__:
        await state.clear()
    try:
        await callback.message.delete()
    except TelegramBadRequest:
        pass
