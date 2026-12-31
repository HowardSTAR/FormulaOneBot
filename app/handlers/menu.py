"""Private-chat navigation. Reuses existing actions with the actual clicker's identity."""
from app.utils.localized_text import bot_text
import asyncio
from importlib import import_module

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.db import get_or_create_user
from app.services.language import set_language
from app.utils.bot_language import language_keyboard, telegram_language
from app.utils.bot_menu_english import menu_text
from app.utils.bot_menu import ALL_MAIN_BUTTONS, SECTIONS, WEB_DESTINATIONS, main_keyboard, section_keyboard
from app.utils.mini_app_links import destination_buttons
from app.utils.safe_send import safe_answer_callback
from app.services.prediction_service import get_prediction_context, parse_utc
from app.utils.telegram_presentation import disabled_button
from app.utils.time_tools import telegram_time
from datetime import datetime, timezone

ACTION_HANDLERS = {
    "next": ("races", "next_race_btn", False),
    "calendar": ("races", "btn_races_ask_year", True),
    "recap": ("insights", "recap", False),
    "drivers": ("drivers", "btn_drivers_ask_year", True),
    "teams": ("teams", "btn_teams_ask_year", True),
    "compare": ("compare", "cmd_compare", True),
    "history": ("insights", "history", False),
    "guide": ("insights", "choose_driver", False),
    "community": ("start", "community_button", False),
    "favorites": ("favorites", "cmd_favorites", False),
    "settings": ("settings", "cmd_settings", True),
    "feedback": ("feedback", "cmd_feedback", True),
    "wallet": ("tickets", "wallet", False),
}


async def section_content(bot, section: str, language: str = "ru"):
    heading, hint, _ = SECTIONS[section]
    heading, hint = menu_text(heading, language), menu_text(hint, language)
    web = None
    if section in WEB_DESTINATIONS:
        try:
            web = await asyncio.wait_for(destination_buttons(bot, [(menu_text(label, language), path, options) for label, path, options in WEB_DESTINATIONS[section]]), timeout=5)
        except asyncio.TimeoutError:
            pass
        if web is None:
            hint += "\n\n" + menu_text('Кнопки Mini App временно недоступны. Попробуйте позже.', language)
    if section == "predictions":
        try:
            context = await asyncio.wait_for(get_prediction_context(), timeout=5)
        except Exception:
            context = {"status": "unavailable"}
        now = datetime.now(timezone.utc)
        opens, deadline = parse_utc(context.get("opens_at_utc")), parse_utc(context.get("deadline_utc"))
        status = None
        if context.get("is_open"):
            hint += "\n\n" + menu_text('Приём открыт. Закрытие: ', language) + telegram_time(deadline)
            if web:
                web.inline_keyboard[0][0].style = "primary"
            if context.get("round"):
                from app.utils.mini_app_links import with_prediction_chat
                web = with_prediction_chat(web, context["season"], context["round"], language == "en")
        elif opens and now < opens:
            status = menu_text('Приём ещё не открыт', language)
            hint += "\n\n" + menu_text('Прогнозы откроются: ', language) + telegram_time(opens)
        elif deadline and now >= deadline:
            status = menu_text('Приём завершён', language)
            hint += "\n\n" + menu_text('Выбор изменить нельзя. Сохранённый прогноз доступен для просмотра.', language)
        else:
            status = menu_text('Сроки уточняются', language)
            hint += "\n\n" + menu_text('Расписание приёма пока не подтверждено.', language)
        if web and status:
            web.inline_keyboard.insert(0, [disabled_button(status)])
    return f"<b>{heading}</b>\n\n{hint}", section_keyboard(section, web, language)


async def open_main_menu(message: Message, state: FSMContext, language=None):
    await state.clear()
    language = language or await telegram_language(message.from_user.id) or "ru"
    text, _ = await section_content(message.bot, "home", language)
    await message.answer(text, reply_markup=main_keyboard(language), parse_mode="HTML")


async def open_section(message: Message, state: FSMContext):
    await state.clear()
    from app.utils.activity_status import ActivityStatus
    language = await telegram_language(message.from_user.id) or "ru"
    async with ActivityStatus(message, menu_text('Открываю раздел…', language)):
        text, keyboard = await section_content(message.bot, ALL_MAIN_BUTTONS[message.text], language)
    await message.answer(text, reply_markup=keyboard, parse_mode="HTML")


async def cancel_action(message: Message, state: FSMContext):
    await state.clear()
    language = await telegram_language(message.from_user.id) or "ru"
    await message.answer(menu_text('Действие отменено. Выберите раздел внизу.', language), reply_markup=main_keyboard(language))


async def navigate(callback: CallbackQuery, state: FSMContext):
    if not isinstance(callback.message, Message) or callback.message.chat.type != "private":
        await safe_answer_callback(callback, bot_text('Откройте меню в личном чате с ботом.'))
        return
    language = await telegram_language(callback.from_user.id) or "ru"
    parts = (callback.data or "").split(":")
    valid = len(parts) == 3 and parts[0] == "nav" and (
        (parts[1] == "section" and parts[2] in SECTIONS)
        or (parts[1] == "action" and parts[2] in ACTION_HANDLERS)
    )
    if not valid:
        await safe_answer_callback(callback, menu_text('Пункт меню устарел. Откройте меню снова.', language))
        return
    # Stop Telegram's spinner before waiting for a data source or Mini App URL.
    await safe_answer_callback(callback)
    if parts[1:] == ["section", "home"]:
        # editMessageText accepts only inline markup: send the reply keyboard
        # again so returning home also restores a lost/hidden client keyboard.
        await open_main_menu(callback.message, state, language)
        return
    await state.clear()
    if parts[1] == "section":
        text, keyboard = await section_content(callback.bot, parts[2], language)
        try:
            await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                await callback.message.answer(text, reply_markup=keyboard, parse_mode="HTML")
        return
    module, name, needs_state = ACTION_HANDLERS[parts[2]]
    action = getattr(import_module(f"app.handlers.{module}"), name)
    # callback.message is authored by the BOT. Never read its sender as the user.
    message = callback.message.model_copy(update={"from_user": callback.from_user, "text": None, "entities": None}).as_(callback.bot)
    if needs_state:
        await action(message, state)
    else:
        await action(message)


async def choose_language(message: Message):
    await message.answer("Выберите язык / Choose your language", reply_markup=language_keyboard())


async def open_language_settings(callback: CallbackQuery):
    await safe_answer_callback(callback)
    if isinstance(callback.message, Message) and callback.message.chat.type == "private":
        await choose_language(callback.message)


async def save_language_choice(callback: CallbackQuery, state: FSMContext):
    if not isinstance(callback.message, Message) or callback.message.chat.type != "private":
        await safe_answer_callback(callback)
        return
    _, origin, language = callback.data.split(":")
    user_id = await get_or_create_user(callback.from_user.id)
    await set_language(user_id, language)
    await safe_answer_callback(callback)
    await state.clear()
    await callback.message.edit_text("Язык: русский" if language == "ru" else "Language: English")
    if origin == "welcome":
        from app.handlers.start import welcome_or_setup
        await welcome_or_setup(callback.message, state, user_id, language)
    else:
        await open_main_menu(callback.message, state, language)


def create_router():
    navigation = Router(name="compact_menu")
    navigation.message.register(choose_language, Command("language"), F.chat.type == "private")
    navigation.callback_query.register(open_language_settings, F.data == "language:open")
    navigation.callback_query.register(save_language_choice, F.data.in_({f"language:{origin}:{code}" for origin in ("welcome", "settings") for code in ("ru", "en")}))
    navigation.message.register(open_main_menu, Command("menu"), F.chat.type == "private")
    navigation.message.register(cancel_action, Command("cancel"), F.chat.type == "private")
    navigation.message.register(open_section, F.text.in_(ALL_MAIN_BUTTONS), F.chat.type == "private")
    navigation.callback_query.register(navigate, F.data.startswith("nav:"))
    return navigation


router = create_router()
