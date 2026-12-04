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
from app.utils.bot_language import telegram_language
from app.session_reminders import SESSION_OPTIONS
from app.services.companion import CHANNELS
from app.services.session_alerts import SESSION_LABELS, next_alert, quiet_at, upcoming_for_settings
from app.utils.time_tools import format_race_time
from app.utils.mini_app_links import mini_app_button
from app.utils.safe_send import safe_answer_callback

settings_router = Router()


class SettingsSG(StatesGroup):
    main_menu = State()
    choosing_timezone = State()
    choosing_notify = State()
    choosing_sessions = State()


# --- ГЕНЕРАЦИЯ СПИСКА ЧАСОВЫХ ПОЯСОВ (UTC) ---
UTC_CAPITALS = {
    -11: "Паго-Паго, Нуук",
    -10: "Гонолулу, Папеэте",
    -9: "Анкоридж, Гамбьер",
    -8: "Лос-Анджелес, Ванкувер, Тихуана",
    -7: "Денвер, Эдмонтон, Феникс",
    -6: "Мехико, Чикаго, Гватемала",
    -5: "Нью-Йорк, Оттава, Богота",
    -4: "Каракас, Ла-Пас, Сантьяго",
    -3: "Буэнос-Айрес, Бразилиа, Монтевидео",
    -2: "Южная Георгия, Фернанду-ди-Норонья",
    -1: "Прая, Понта-Делгада",
    0: "Лондон, Рейкьявик, Аккра",
    1: "Париж, Берлин, Рим",
    2: "Киев, Афины, Хельсинки",
    3: "Москва, Стамбул, Эр-Рияд",
    4: "Абу-Даби, Баку, Тбилиси",
    5: "Ташкент, Исламабад, Мальдивы (Мале)",
    6: "Астана, Дакка, Бишкек",
    7: "Бангкок, Джакарта, Пномпень",
    8: "Пекин, Сингапур, Куала-Лумпур",
    9: "Токио, Сеул, Пхеньян",
    10: "Канберра, Порт-Морсби, Владивосток",
    11: "Хониара, Нумеа, Магадан",
    12: "Веллингтон, Сува, Тарава",
}


def build_utc_zones_with_capitals() -> dict[str, str]:
    zones: dict[str, str] = {}
    for i in range(-11, 13):
        capitals = UTC_CAPITALS.get(i, "")
        if i == 0:
            label = f"UTC (GMT) — {capitals}" if capitals else "UTC (GMT)"
            tz_key = "UTC"
        else:
            user_sign = "+" if i > 0 else "-"
            base = f"UTC{user_sign}{abs(i)}"
            label = f"{base} ({capitals})" if capitals else base
            sys_sign = "-" if i > 0 else "+"
            tz_key = f"Etc/GMT{sys_sign}{abs(i)}"
        zones[label] = tz_key
    return zones


UTC_ZONES = build_utc_zones_with_capitals()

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


async def _show_main_settings(message_or_callback, state: FSMContext, user_id: int, is_edit: bool = False):
    """Отрисовка главного меню настроек"""
    # 1. Получаем настройки пользователя по telegram_id
    user_settings = await get_user_settings(user_id)

    tz = user_settings.get("timezone", "Europe/Moscow")
    intervals = user_settings["notify_before_minutes"]
    notifications_enabled = user_settings.get("notifications_enabled", False)
    results_spoiler = user_settings.get("results_spoiler", False)
    channel = user_settings.get("notification_channel")
    channel_labels = {key: (ru, en) for key, ru, en in CHANNELS}
    delivery = channel_labels.get(channel, ("Подключённые каналы", "Connected channels"))
    english = await telegram_language(user_id) == "en"

    # 2. Форматируем часовой пояс
    tz_label = "Неизвестно"
    for label, val in UTC_ZONES.items():
        if val == tz:
            tz_label = label
            break
    if tz == "Europe/Moscow":
        tz_label = "Europe/Moscow (Москва, Минск, Стамбул)"

    # 3. Форматируем время
    notify_str = ", ".join(format_notify_time(value) for value in intervals) if intervals else "выключено"

    # 4. Форматируем статус уведомлений
    notif_status = "🔔 Со звуком" if notifications_enabled else "🔕 Без звука"
    reminder_line = f"⏰ <b>Напоминать за:</b> {notify_str} до выбранных сессий\n" if intervals else "⏰ <b>Напоминания о старте:</b> выключены\n"

    text = (
        "⚙️ <b>Настройки TurboTears</b>\n\n"
        f"🌍 <b>Часовой пояс:</b> {tz_label}\n"
        f"{reminder_line}"
        f"<b>Доставка:</b> {delivery[0]}\n"
        f"<b>Звук сообщений Telegram:</b> {notif_status}\n\n"
        f"<b>Результаты:</b> {'фото скрыты спойлером' if results_spoiler else 'видны сразу'}\n\n"
        "Сообщения приходят в обоих режимах. «Без звука» отключает только звук в Telegram.\n\n"
        "<i>С 21:00 до 10:00 по вашему времени уведомления приходят в тихом режиме (без звука).</i>\n\n"
        "<i>Выбери параметр для изменения:</i>"
    )

    kb = InlineKeyboardBuilder()
    kb.button(text=f"Звук: {notif_status}", callback_data="toggle_notifications")
    kb.button(text=f"Результаты: {'спойлер' if results_spoiler else 'видны'}", callback_data="toggle_results_spoiler")
    kb.button(text=f"⏰ Напоминать за ({notify_str})", callback_data="change_notify")
    kb.button(text=f"🌍 Часовой пояс ({tz_label})", callback_data="change_tz")
    kb.button(text="Язык / Language", callback_data="language:open")
    kb.button(text="❌ Закрыть", callback_data="close_settings")
    kb.button(text="🏁 Выбрать сессии для напоминаний", callback_data="change_sessions")
    if english:
        sound = "🔔 On" if notifications_enabled else "🔕 Silent"
        results = "photos hidden behind spoilers" if results_spoiler else "shown immediately"
        reminder_times = ", ".join(f"{minutes} min" for minutes in intervals)
        reminders = f"⏰ <b>Remind me:</b> {reminder_times} before selected sessions" if intervals else "⏰ <b>Session reminders:</b> off"
        text = (
            "⚙️ <b>TurboTears settings</b>\n\n"
            f"🌍 <b>Time zone:</b> {tz}\n"
            f"{reminders}\n"
            f"<b>Delivery:</b> {delivery[1]}\n"
            f"<b>Telegram message sound:</b> {sound}\n"
            f"<b>Results:</b> {results}\n\n"
            "Messages still arrive in silent mode. Notifications are silent from 21:00 to 10:00 in your time zone.\n\n"
            "<i>Choose a setting to change.</i>"
        )
        kb = InlineKeyboardBuilder()
        kb.button(text=f"Sound: {sound}", callback_data="toggle_notifications")
        kb.button(text="Results: spoilers on" if results_spoiler else "Results: visible", callback_data="toggle_results_spoiler")
        kb.button(text="⏰ Reminder intervals", callback_data="change_notify")
        kb.button(text=f"🌍 Time zone ({tz})", callback_data="change_tz")
        kb.button(text="Language / Язык", callback_data="language:open")
        kb.button(text="❌ Close", callback_data="close_settings")
        kb.button(text="🏁 Select sessions for reminders", callback_data="change_sessions")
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
    kb.button(text="Notification preferences" if english else "Категории и доставка", callback_data="companion:settings")
    kb.adjust(1)  # Кнопки в один столбец

    keyboard = kb.as_markup()
    if channel == "web":
        push = await mini_app_button(message_or_callback.bot, "Enable device push" if english else "Включить push на устройстве", "/notifications")
        if push:
            keyboard.inline_keyboard.insert(0, push.inline_keyboard[0])
    await state.update_data(settings=user_settings)

    if isinstance(message_or_callback, types.CallbackQuery):
        try:
            await message_or_callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        except TelegramBadRequest:
            pass  # Игнорируем ошибку, если текст не изменился (пользователь спамит по кнопке)
    else:
        await message_or_callback.answer(text, reply_markup=keyboard, parse_mode="HTML")

    await state.set_state(SettingsSG.main_menu)


def get_tz_keyboard(language: str = "ru"):
    kb = InlineKeyboardBuilder()
    for label, tz_key in UTC_ZONES.items():
        display = label.split(" (", 1)[0] if language == "en" else label
        kb.button(text=display, callback_data=f"set_tz:{tz_key}")
    kb.button(text="Europe/Moscow" if language == "en" else "Europe/Moscow (Москва, Минск, Стамбул)", callback_data="set_tz:Europe/Moscow")
    kb.button(text="« Back" if language == "en" else "« Назад", callback_data="back_to_settings")
    kb.adjust(2)
    return kb.as_markup()


def get_notify_keyboard(current_val: int | list[int], language: str = "ru"):
    selected = {current_val} if isinstance(current_val, int) else set(current_val)
    kb = InlineKeyboardBuilder()
    for label, val in NOTIFY_OPTIONS.items():
        mark = "✅ " if val in selected else ""
        display = f"{val} min" if language == "en" else label
        kb.button(text=f"{mark}{display}", callback_data=f"set_not:{val}", style="success" if val in selected else None)
    kb.button(text="Done" if language == "en" else "Готово", callback_data="back_to_settings", style="primary")
    kb.adjust(2)
    return kb.as_markup()


async def show_notify_settings(callback, state):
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
    await callback.message.edit_text(text, reply_markup=get_notify_keyboard(selected, language), parse_mode="HTML")
    await state.set_state(SettingsSG.choosing_notify)


@settings_router.callback_query(F.data == "companion:settings", SettingsSG.main_menu)
async def choose_delivery(callback: types.CallbackQuery, state: FSMContext):
    from app.handlers.companion import open_alert_settings
    await safe_answer_callback(callback)
    await open_alert_settings(callback, state)


async def show_session_settings(callback, state):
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
    await callback.message.edit_text(text, reply_markup=kb.as_markup())
    await state.set_state(SettingsSG.choosing_sessions)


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
    async with db.write_lock:
        await db.conn.execute("UPDATE users SET reminder_sessions=(reminder_sessions | ?) - (reminder_sessions & ?) WHERE telegram_id=?",
                              (bit, bit, callback.from_user.id))
        await db.conn.commit()
    await show_session_settings(callback, state)


@settings_router.callback_query(F.data == "race_recap_toggle", SettingsSG.choosing_sessions)
async def cb_toggle_race_recap(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    async with db.write_lock:
        await db.conn.execute("UPDATE users SET race_recap_enabled=1-race_recap_enabled WHERE telegram_id=?",
                              (callback.from_user.id,))
        await db.conn.commit()
    await show_session_settings(callback, state)


@settings_router.message(F.text.in_({"⚙️ Настройки", "⚙️ Settings"}))
@settings_router.message(Command("settings"))
async def cmd_settings(message: Message, state: FSMContext):
    await _show_main_settings(message, state, message.from_user.id, is_edit=False)


@settings_router.callback_query(F.data.startswith("settings_race_"))
async def cb_settings_from_race(callback: types.CallbackQuery, state: FSMContext):
    """
    Вход в настройки из карточки ближайшего этапа.
    """
    await safe_answer_callback(callback)
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True)


# --- НОВЫЙ ХЕНДЛЕР: Переключение тумблера уведомлений ---
@settings_router.callback_query(F.data == "toggle_notifications", SettingsSG.main_menu)
async def cb_toggle_notifications(callback: types.CallbackQuery, state: FSMContext):
    # Получаем текущий статус
    user_settings = await get_user_settings(callback.from_user.id)
    current_status = user_settings.get("notifications_enabled", False)

    # Меняем статус на противоположный (True на False, False на True)
    new_status = not current_status

    # Сохраняем в БД (передаем как int: 1 или 0)
    await update_user_setting(callback.from_user.id, "notifications_enabled", int(new_status))

    # Перерисовываем меню, чтобы лампочка сменилась с 🔴 на 🟢
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True)


@settings_router.callback_query(F.data == "toggle_results_spoiler", SettingsSG.main_menu)
async def cb_toggle_results_spoiler(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    current = await get_user_settings(callback.from_user.id)
    await update_user_setting(callback.from_user.id, "results_spoiler", int(not current.get("results_spoiler", False)))
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True)


@settings_router.callback_query(F.data == "change_tz", SettingsSG.main_menu)
async def cb_change_tz(callback: types.CallbackQuery, state: FSMContext):
    text = "🌍 <b>Выбери свой часовой пояс:</b>\n<i>Это нужно, чтобы расписание гонок отображалось корректно.</i>"
    language = await telegram_language(callback.from_user.id) or "ru"
    if language == "en":
        text = "🌍 <b>Choose your time zone</b>\n<i>This keeps race schedule times accurate.</i>"
    await callback.message.edit_text(text, reply_markup=get_tz_keyboard(language), parse_mode="HTML")
    await state.set_state(SettingsSG.choosing_timezone)


@settings_router.callback_query(F.data.startswith("set_tz:"), SettingsSG.choosing_timezone)
async def cb_set_tz(callback: types.CallbackQuery, state: FSMContext):
    new_tz = callback.data.split(":", 1)[1]
    await update_user_setting(callback.from_user.id, "timezone", new_tz)
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True)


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
    await show_notify_settings(callback, state)


@settings_router.callback_query(F.data == "back_to_settings")
async def cb_back(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    await _show_main_settings(callback, state, callback.from_user.id, is_edit=True)


@settings_router.callback_query(F.data == "close_settings")
async def cb_close(callback: types.CallbackQuery, state: FSMContext):
    try:
        await callback.message.delete()
    except Exception:
        pass
    await state.clear()
