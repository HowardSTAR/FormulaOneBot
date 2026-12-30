"""A short, optional first-run setup and a shortcut to revisit it."""
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.db import get_or_create_user, get_user_settings
from app.services.companion import CHANNELS, INTERESTS, TOPICS, preferences, save
from app.utils.bot_language import telegram_language
from app.utils.mini_app_links import destination_buttons
from app.utils.safe_send import safe_answer_callback

router = Router(name="companion")
SESSIONS = ((4, "Гонка", "Race"), (1, "Практики FP1–FP3", "Practice FP1–FP3"),
            (2, "Квалификация", "Qualifying"), (24, "Спринт и его квалификация", "Sprint and sprint qualifying"))


class Setup(StatesGroup):
    interests = State()
    alerts = State()


def button(label, action):
    return [InlineKeyboardButton(text=label, callback_data=f"companion:{action}")]


async def begin(message, state, user_id, language):
    current = await preferences(user_id)
    if not current:
        return
    english = language == "en"
    existing = current["companion_interest"]
    await state.set_state(Setup.interests)
    await state.update_data(language=language, interest=existing, channel=current["notification_channel"],
                            topics=current["notification_topics"], sessions=current["reminder_sessions"],
                            sound=bool(current["notifications_enabled"]), settings=False)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        *(button(item[2 if english else 1], f"interest:{key}") for key, item in INTERESTS.items()),
        button("Skip for now" if english else "Пропустить", "skip"),
    ])
    await message.answer(
        "<b>TurboTears · your race weekend guide</b>\n\nPick what brings you here. In the Mini App you can see the full schedule, results and leagues."
        if english else
        "<b>TurboTears · ваш путеводитель по уик-энду</b>\n\nЧто вам интереснее? В Mini App есть полное расписание, результаты и лиги.",
        reply_markup=keyboard, parse_mode="HTML",
    )


@router.message(Command("setup"), F.chat.type == "private")
async def open_setup(message: Message, state: FSMContext):
    await begin(message, state, await get_or_create_user(message.from_user.id),
                await telegram_language(message.from_user.id) or "ru")


async def open_alert_settings(callback, state):
    telegram_id = callback.from_user.id
    current = await preferences(await get_or_create_user(telegram_id))
    await state.update_data(language=await telegram_language(telegram_id) or "ru", interest=None,
                            channel=current["notification_channel"] or "telegram",
                            topics=current["notification_topics"], sessions=current["reminder_sessions"],
                            sound=bool(current["notifications_enabled"]), settings=True)
    await state.set_state(Setup.alerts)
    await show_alerts(callback, state)


async def show_alerts(callback, state):
    draft = await state.get_data()
    en = draft["language"] == "en"
    text = ("<b>What should I send you?</b>\nSession reminders use your lead time in /settings."
            if en else "<b>О чём вам напоминать?</b>\nВремя до старта можно изменить в /settings.")
    rows = []
    for key, choices in (("sessions", SESSIONS), ("topics", TOPICS)):
        for bit, ru, english in choices:
            selected = draft[key] & bit == bit
            rows.append(button(f"{'✓' if selected else '○'} {english if en else ru}", f"{key}:{bit}"))
    for key, ru, english in CHANNELS:
        rows.append(button(f"{'✓' if draft['channel'] == key else '○'} {english if en else ru}", f"channel:{key}"))
    if draft["channel"] == "telegram":
        rows.append(button(("Sound on" if draft["sound"] else "Silent") if en else
                           ("Со звуком" if draft["sound"] else "Без звука"), "sound"))
    back = ("Cancel" if en else "Отмена") if draft.get("settings") else ("Skip for now" if en else "Пропустить")
    rows.extend([button("Save" if en else "Сохранить", "save"), button(back, "skip")])
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")


@router.callback_query(Setup.interests, F.data.startswith("companion:interest:"), F.message.chat.type == "private")
async def choose_interest(callback: CallbackQuery, state: FSMContext):
    interest = callback.data.rsplit(":", 1)[1]
    await safe_answer_callback(callback)
    if interest not in INTERESTS:
        return
    draft = await state.get_data()
    suggestions = {"weekend": (4, 1), "predictions": (0, 2), "guide": (0, 0)}
    if not draft["interest"] and not draft["sessions"] and not draft["topics"]:
        sessions, topics = suggestions[interest]
        await state.update_data(sessions=sessions, topics=topics)
    await state.update_data(interest=interest, channel=("telegram" if not draft["interest"] and not draft["sessions"] and not draft["topics"] else draft["channel"] or "telegram"))
    await state.set_state(Setup.alerts)
    await show_alerts(callback, state)


@router.callback_query(Setup.alerts, F.data.startswith("companion:"), F.message.chat.type == "private")
@router.callback_query(Setup.interests, F.data == "companion:skip", F.message.chat.type == "private")
async def change_alerts(callback: CallbackQuery, state: FSMContext):
    _, action, *value = callback.data.split(":")
    draft = await state.get_data()
    await safe_answer_callback(callback)
    if action in ("save", "skip"):
        user_id = await get_or_create_user(callback.from_user.id)
        en = draft["language"] == "en"
        if draft.get("settings"):
            if action == "save":
                await save(user_id, **{name: draft[name] for name in ("channel", "topics", "sessions", "sound")})
            from app.handlers.settings import _show_main_settings
            await _show_main_settings(callback, state, callback.from_user.id, is_edit=True, saved=action == "save")
            return
        if action == "save":
            await save(user_id, **{name: draft[name] for name in ("interest", "channel", "topics", "sessions", "sound")})
            interest = draft["interest"]
        else:
            current = await preferences(user_id)
            interest = current["companion_interest"]
            if not interest:
                await save(user_id, interest="skipped")
        await state.clear()
        from app.handlers.start import send_welcome
        route = INTERESTS.get(interest, INTERESTS["weekend"])[0]
        links = [("Open Mini App" if en else "Открыть Mini App", route, {})]
        if action == "save" and draft["channel"] == "web":
            links.insert(0, ("Enable device push" if en else "Включить push на устройстве", "/notifications", {}))
        keyboard = await destination_buttons(callback.bot, links)
        if action == "save":
            from app.handlers.settings import saved_summary
            message = saved_summary(await get_user_settings(callback.from_user.id), en)
        else:
            message = "You can configure reminders later with /setup." if en else "Напоминания можно настроить позже через /setup."
        await callback.message.edit_text(message, reply_markup=keyboard)
        await send_welcome(callback.message, draft["language"])
        return
    if action in ("topics", "sessions") and value:
        options = TOPICS if action == "topics" else SESSIONS
        if value[0] not in {str(item[0]) for item in options}:
            return
        bit = int(value[0])
        current = draft[action]
        await state.update_data(**{action: (current & ~bit) if current & bit == bit else (current | bit)})
    elif action == "channel" and value and value[0] in {item[0] for item in CHANNELS}:
        if draft["channel"] == value[0]:
            return
        await state.update_data(channel=value[0])
    elif action == "sound":
        await state.update_data(sound=not draft["sound"])
    else:
        return
    await show_alerts(callback, state)
