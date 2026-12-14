"""Real aiogram routing, with a local transport: no Telegram or production DB calls."""
import asyncio
from datetime import datetime, timezone
from importlib import import_module
from unittest.mock import AsyncMock

import pandas as pd
import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto, SendVideo
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, PhotoSize, ReplyKeyboardMarkup, Update, User, Video

from app.handlers import insights, menu, start
from app.utils.bot_menu import MAIN_BUTTONS, SECTIONS, WEB_DESTINATIONS, main_keyboard, section_keyboard

ACTOR = User(id=777, is_bot=False, first_name="Participant")
BOT_AUTHOR = User(id=123456, is_bot=True, first_name="F1Hub")


class LocalSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.methods = []

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        self.methods.append(method)
        if isinstance(method, (SendMessage, EditMessageText)):
            return Message(message_id=getattr(method, "message_id", None) or len(self.methods),
                           date=datetime.now(timezone.utc), chat=Chat(id=method.chat_id, type="private"),
                           from_user=BOT_AUTHOR, text=method.text,
                           reply_markup=method.reply_markup if isinstance(method.reply_markup, InlineKeyboardMarkup) else None).as_(bot)
        return True

    async def stream_content(self, url, **kwargs):
        yield b""


@pytest.fixture
def navigation(monkeypatch, db_session):
    monkeypatch.setenv("MINI_APP_URL", "https://example.test/?source=telegram")
    monkeypatch.setattr(menu, "get_prediction_context", AsyncMock(return_value={"status": "unavailable"}))
    session = LocalSession()
    bot = Bot("123456:LOCAL_TEST", session=session)
    dispatcher = Dispatcher()
    dispatcher.include_router(menu.create_router())
    state = dispatcher.fsm.get_context(bot=bot, chat_id=ACTOR.id, user_id=ACTOR.id)
    return bot, dispatcher, state, session


def user_message(bot, text):
    return Message(message_id=10, date=datetime.now(timezone.utc),
                   chat=Chat(id=ACTOR.id, type="private"), from_user=ACTOR, text=text).as_(bot)


def clicked(bot, data, *, private=True):
    message = Message(message_id=20, date=datetime.now(timezone.utc), from_user=BOT_AUTHOR,
                      chat=Chat(id=ACTOR.id if private else -100123, type="private" if private else "supergroup"),
                      text="Menu").as_(bot)
    return CallbackQuery(id="test", from_user=ACTOR, chat_instance="test", message=message, data=data).as_(bot)


def test_keyboard_is_two_rows_and_all_old_actions_are_reachable():
    keyboard = main_keyboard()
    assert [len(row) for row in keyboard.keyboard] == [2, 2]
    assert [button.text for row in keyboard.keyboard for button in row] == list(MAIN_BUTTONS)
    payload = keyboard.model_dump(exclude_none=True)
    assert payload["resize_keyboard"] is True
    assert payload["is_persistent"] is True
    assert payload["one_time_keyboard"] is False
    seen, pending, actions = set(), list(MAIN_BUTTONS.values()), set()
    while pending:
        section = pending.pop()
        if section in seen:
            continue
        seen.add(section)
        keyboard = section_keyboard(section)
        for row in keyboard.inline_keyboard if keyboard else []:
            assert len(row) <= 2
            for button in row:
                assert len(button.callback_data.encode()) <= 64
                _, kind, target = button.callback_data.split(":")
                if kind == "section": pending.append(target)
                else: actions.add(target)
    assert seen == set(SECTIONS)
    assert actions == set(menu.ACTION_HANDLERS)  # none of the twelve old buttons was lost
    assert not any("admin" in path for buttons in WEB_DESTINATIONS.values() for _, path, _ in buttons)


@pytest.mark.asyncio
@pytest.mark.parametrize("label", list(MAIN_BUTTONS))
async def test_main_buttons_escape_year_or_feedback_input(navigation, label):
    bot, dispatcher, state, session = navigation
    fallback = Router()
    waiting_handler = AsyncMock()
    async def waiting_message(message):
        await waiting_handler(message)
    fallback.message.register(waiting_message)
    dispatcher.include_router(fallback)
    await state.set_state("FeedbackState:waiting_for_message")
    await state.update_data(year=1997, feedback="not sent")
    await dispatcher.feed_update(bot, Update(update_id=1, message=user_message(bot, label)))
    waiting_handler.assert_not_awaited()
    assert await state.get_state() is None and await state.get_data() == {}
    assert any(isinstance(method, SendMessage) for method in session.methods)


@pytest.mark.asyncio
async def test_submenus_edit_the_same_message_and_have_back_navigation(navigation):
    bot, dispatcher, state, session = navigation
    await state.set_state("DriversYearState:year")
    for index, section in enumerate(("stats", "guides", "sections")):
        await dispatcher.feed_update(bot, Update(update_id=index, callback_query=clicked(bot, f"nav:section:{section}")))
        assert isinstance(session.methods[-2], AnswerCallbackQuery)
        result = session.methods[-1]
        assert isinstance(result, EditMessageText) and result.message_id == 20
        assert result.reply_markup.inline_keyboard[-1][0].text.startswith("←")
    assert await state.get_state() is None
    assert not any(isinstance(method, SendMessage) for method in session.methods)


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [None, "FeedbackState:waiting_for_message", "DriversYearState:year"])
async def test_home_button_resends_persistent_keyboard_even_when_client_lost_it(navigation, pending):
    bot, dispatcher, state, session = navigation
    await state.set_state(pending)
    await state.update_data(year=1997, feedback="not sent")
    # Repeated visits must restore the keyboard too; editing identical text cannot do that.
    for update_id in (1, 2):
        await dispatcher.feed_update(bot, Update(update_id=update_id, callback_query=clicked(bot, "nav:section:home")))
        assert isinstance(session.methods[-2], AnswerCallbackQuery)
        result = session.methods[-1]
        assert isinstance(result, SendMessage) and result.chat_id == ACTOR.id
        assert "Главное меню" in result.text
        assert isinstance(result.reply_markup, ReplyKeyboardMarkup)
        assert result.reply_markup == main_keyboard()
        assert result.reply_markup.is_persistent is True
        assert result.reply_markup.one_time_keyboard is False
    assert await state.get_state() is None and await state.get_data() == {}
    assert not any(isinstance(method, EditMessageText) for method in session.methods)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", list(menu.ACTION_HANDLERS))
async def test_callbacks_reuse_actions_with_clicker_not_bot_identity(navigation, monkeypatch, action):
    bot, dispatcher, state, session = navigation
    module, function, needs_state = menu.ACTION_HANDLERS[action]
    async def handle(message, *args):
        assert isinstance(session.methods[0], AnswerCallbackQuery)
        assert message.from_user.id == ACTOR.id != BOT_AUTHOR.id
        assert message.chat.id == ACTOR.id and message.bot is bot
        assert message.text is None  # a menu title cannot become an input/command
        assert await state.get_state() is None
        if needs_state:
            assert len(args) == 1 and args[0].key == state.key
        else:
            assert args == ()
    handler = AsyncMock(side_effect=handle)
    monkeypatch.setattr(import_module(f"app.handlers.{module}"), function, handler)
    await state.set_state("OldState:year")
    await dispatcher.feed_update(bot, Update(update_id=1, callback_query=clicked(bot, f"nav:action:{action}")))
    handler.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['text', 'photo', 'video'])
async def test_broadcast_feedback_button_accepts_message_and_media(navigation, monkeypatch, kind):
    monkeypatch.setenv("TT_TICKETS","0")  # Compatibility path for deployments without tickets
    from app.handlers import feedback
    from app.utils.broadcast_draft import parse_buttons
    from app.utils.mini_app_links import destination_buttons

    bot, dispatcher, state, session = navigation
    legacy = Router()
    legacy.message.register(feedback.process_feedback_message, feedback.FeedbackState.waiting_for_message)
    dispatcher.include_router(legacy)
    monkeypatch.setattr(feedback, 'get_primary_admin_telegram_id', lambda: 999)
    text = 'Новое в F1Hub\n/button 📩 Связь с админом | bot:feedback'
    _, _, buttons = parse_buttons(text, text)
    keyboard = await destination_buttons(bot, buttons)
    await dispatcher.feed_update(bot, Update(update_id=1, callback_query=clicked(bot, keyboard.inline_keyboard[0][0].callback_data)))
    assert await state.get_state() == feedback.FeedbackState.waiting_for_message.state
    prompt = session.methods[-1]
    assert prompt.chat_id == ACTOR.id and 'фото' in prompt.text and 'видео' in prompt.text
    assert prompt.reply_markup.inline_keyboard[0][0].callback_data == 'cancel_feedback'

    message = user_message(bot, 'Описание ошибки')
    if kind == 'photo':
        message = message.model_copy(update={'text': None, 'caption': 'Описание ошибки', 'photo': [PhotoSize(file_id='photo', file_unique_id='p', width=100, height=100)]})
    elif kind == 'video':
        message = message.model_copy(update={'text': None, 'caption': 'Описание ошибки', 'video': Video(file_id='video', file_unique_id='v', width=100, height=100, duration=1)})
    await dispatcher.feed_update(bot, Update(update_id=2, message=message))
    admin_methods = [method for method in session.methods if getattr(method, 'chat_id', None) == 999]
    assert len(admin_methods) == 2
    forwarded = admin_methods[-1]
    assert isinstance(forwarded, {'text': SendMessage, 'photo': SendPhoto, 'video': SendVideo}[kind])
    assert getattr(forwarded, 'text' if kind == 'text' else 'caption') == 'Описание ошибки'
    assert await state.get_state() is None
    assert 'отправлено' in session.methods[-1].text


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["/menu", "/cancel"])
async def test_restore_menu_clears_pending_input_without_sending_feedback(navigation, command):
    bot, dispatcher, state, session = navigation
    await state.set_state("FeedbackState:waiting_for_message")
    await dispatcher.feed_update(bot, Update(update_id=1, message=user_message(bot, command)))
    result = session.methods[-1]
    assert isinstance(result, SendMessage)
    assert result.chat_id == ACTOR.id
    assert len(result.reply_markup.keyboard) == 2
    assert result.reply_markup.is_persistent is True
    assert result.reply_markup.one_time_keyboard is False
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_driver_year_input_still_works_after_opening_from_submenu(navigation, monkeypatch):
    from app.handlers import drivers
    bot, dispatcher, state, session = navigation
    legacy = Router()
    legacy.message.register(drivers.drivers_year_from_text, drivers.DriversYearState.year)
    dispatcher.include_router(legacy)
    send = AsyncMock()
    monkeypatch.setattr(drivers, "_send_drivers_for_year", send)
    await dispatcher.feed_update(bot, Update(update_id=1, callback_query=clicked(bot, "nav:action:drivers")))
    assert await state.get_state() == drivers.DriversYearState.year.state
    assert "год" in session.methods[-1].text
    await dispatcher.feed_update(bot, Update(update_id=2, message=user_message(bot, "1997")))
    assert send.await_args.args[1] == 1997
    assert send.await_args.kwargs == {"telegram_id": ACTOR.id}
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_start_is_one_short_message_and_does_not_change_preferences(navigation, monkeypatch):
    bot, _, state, session = navigation
    create_user = AsyncMock(return_value=1)
    monkeypatch.setattr(start, "get_or_create_user", create_user)
    monkeypatch.setattr(start, "get_language", AsyncMock(return_value="ru"))
    await state.set_state("OldState:year")
    await start.cmd_start(user_message(bot, "/start"), state)
    create_user.assert_awaited_once_with(ACTOR.id)
    assert len(session.methods) == 1
    assert len(session.methods[0].text) < 450
    assert len(session.methods[0].reply_markup.keyboard) == 2
    assert session.methods[0].reply_markup.is_persistent is True
    assert session.methods[0].reply_markup.one_time_keyboard is False
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_group_start_has_no_private_keyboard_or_account_changes(navigation, monkeypatch):
    bot, _, state, session = navigation
    create_user = AsyncMock()
    monkeypatch.setattr(start, "get_or_create_user", create_user)
    message = user_message(bot, "/start").model_copy(update={"chat": Chat(id=-100123, type="supergroup")})
    await start.cmd_start(message, state)
    create_user.assert_not_awaited()
    assert session.methods[-1].reply_markup is None and "/f1" in session.methods[-1].text


@pytest.mark.asyncio
@pytest.mark.parametrize("data", ["nav:action:unknown", "nav:section:unknown", "nav:action:settings:other", "nav:"])
async def test_unknown_menu_callback_is_safe_and_does_not_clear_input(navigation, data):
    bot, dispatcher, state, session = navigation
    await state.set_state("OldState:year")
    await dispatcher.feed_update(bot, Update(update_id=1, callback_query=clicked(bot, data)))
    assert len(session.methods) == 1 and isinstance(session.methods[0], AnswerCallbackQuery)
    assert await state.get_state() == "OldState:year"


@pytest.mark.asyncio
@pytest.mark.parametrize("data", ["nav:action:settings", "nav:section:home"])
async def test_group_callbacks_cannot_open_personal_actions(navigation, data):
    bot, dispatcher, state, session = navigation
    await dispatcher.feed_update(bot, Update(update_id=1, callback_query=clicked(bot, data, private=False)))
    assert len(session.methods) == 1 and isinstance(session.methods[0], AnswerCallbackQuery)
    assert "личном чате" in session.methods[0].text


@pytest.mark.asyncio
async def test_miniapp_buttons_keep_exact_destinations_and_timeout_has_a_back_button(navigation, monkeypatch):
    bot, _, _, _ = navigation
    text, markup = await menu.section_content(bot, "predictions")
    assert markup.inline_keyboard[0][0].disabled is not None
    assert [button.web_app.url for row in markup.inline_keyboard for button in row if button.web_app] == [
        "https://example.test/predictions?source=telegram&tab=form",
        "https://example.test/predictions?source=telegram&tab=leaderboard",
        "https://example.test/predictions?source=telegram&tab=leagues",
    ]
    monkeypatch.setattr(menu, "destination_buttons", AsyncMock(side_effect=asyncio.TimeoutError()))
    text, markup = await menu.section_content(bot, "predictions")
    assert "временно недоступны" in text
    assert markup.inline_keyboard[-1][0].callback_data == "nav:section:home"
    monkeypatch.setattr(menu, "destination_buttons", AsyncMock(return_value=None))
    assert "временно недоступны" in (await menu.section_content(bot, "games"))[0]


@pytest.mark.asyncio
async def test_all_drivers_remain_available_in_small_editable_pages(navigation, monkeypatch):
    bot, _, _, session = navigation
    roster = pd.DataFrame([{"givenName": f"Pilot {i}", "familyName": "Family", "driverCode": f"D{i:02}"} for i in range(22)])
    monkeypatch.setattr(insights, "get_driver_standings_async", AsyncMock(return_value=roster))
    seen = []
    for page in range(4):
        await insights._driver_picker(clicked(bot, "x").message, page, edit=page > 0)
        result = session.methods[-1]
        assert isinstance(result, SendMessage if page == 0 else EditMessageText)
        rows = result.reply_markup.inline_keyboard
        pilots = [button for row in rows for button in row if (button.callback_data or "").startswith("insights:driver:")]
        assert len(pilots) <= 6 and len(rows) <= 5
        seen.extend(button.text for button in pilots)
        assert f"Страница {page + 1} из 4" in result.text
        assert rows[-1][0].callback_data == "nav:section:guides"
    assert len(seen) == len(set(seen)) == 22


@pytest.mark.asyncio
async def test_driver_page_acknowledges_before_loading_and_rejects_invalid_input(navigation, monkeypatch):
    bot, _, _, session = navigation
    picker = AsyncMock()
    monkeypatch.setattr(insights, "_driver_picker", picker)
    await insights.driver_page_callback(clicked(bot, "insights:drivers:page:1"))
    assert isinstance(session.methods[0], AnswerCallbackQuery)
    assert picker.await_args.args[1] == 1 and picker.await_args.kwargs == {"edit": True}
    picker.reset_mock()
    await insights.driver_page_callback(clicked(bot, "insights:drivers:page:bad"))
    picker.assert_not_awaited()


@pytest.mark.asyncio
async def test_first_start_offers_both_languages_and_remembers_choice(navigation):
    bot, dispatcher, state, session = navigation
    await start.cmd_start(user_message(bot, "/start"), state)
    welcome = session.methods[-1]
    assert "Добро пожаловать" in welcome.text and "Welcome" in welcome.text
    buttons = welcome.reply_markup.inline_keyboard[0]
    assert [button.text for button in buttons] == ["RU", "EN"]

    await dispatcher.feed_update(bot, Update(update_id=1, callback_query=clicked(bot, buttons[1].callback_data)))
    assert await menu.telegram_language(ACTOR.id) == "en"
    from app.handlers import companion
    from app.services.companion import preferences

    assert "race weekend guide" in session.methods[-1].text
    await companion.choose_interest(clicked(bot, "companion:interest:weekend"), state)
    await companion.change_alerts(clicked(bot, "companion:sessions:1"), state)
    await companion.change_alerts(clicked(bot, "companion:save"), state)
    saved = await preferences(await start.get_or_create_user(ACTOR.id))
    assert saved["companion_interest"] == "weekend" and saved["reminder_sessions"] == 5
    assert saved["notification_channel"] == "telegram" and saved["notification_topics"] == 1
    assert isinstance(session.methods[-1], SendMessage)
    assert session.methods[-1].reply_markup.keyboard[0][0].text == "🏁 Race weekend"
    await dispatcher.feed_update(bot, Update(update_id=2, message=user_message(bot, "🏁 Race weekend")))
    assert "Next race, weekend schedule" in session.methods[-1].text

    await start.cmd_start(user_message(bot, "/start"), state)
    assert isinstance(session.methods[-1].reply_markup, ReplyKeyboardMarkup)
    await dispatcher.feed_update(bot, Update(update_id=3, callback_query=clicked(bot, "language:open")))
    buttons = session.methods[-1].reply_markup.inline_keyboard[0]
    await dispatcher.feed_update(bot, Update(update_id=4, callback_query=clicked(bot, buttons[0].callback_data)))
    assert await menu.telegram_language(ACTOR.id) == "ru"
    assert session.methods[-1].reply_markup.keyboard[0][0].text == "🏁 Уик-энд"


@pytest.mark.asyncio
async def test_english_command_uses_saved_language_without_changing_callback_ids(navigation):
    from app.handlers import compare, guest
    from app.middlewares.language import LanguageMiddleware
    from app.utils.localized_text import BOT_LANGUAGE

    bot, dispatcher, state, session = navigation
    dispatcher.update.outer_middleware(LanguageMiddleware())
    dispatcher.include_router(compare.router)
    account_id = await menu.get_or_create_user(ACTOR.id)
    await menu.set_language(account_id, "en")
    command = user_message(bot, "/compare")
    await dispatcher.feed_update(bot, Update(update_id=42, message=command))
    result = session.methods[-1]
    assert "Choose drivers or teams" in result.text
    buttons = result.reply_markup.inline_keyboard[0]
    assert [button.callback_data.split(":")[-1] for button in buttons] == ["drivers", "teams"]
    assert BOT_LANGUAGE.get() == "ru"
    assert guest.parse_query("@F1HubBot next race", "F1HubBot") == ("next", [])


@pytest.mark.asyncio
async def test_ticket_confirmation_routing_and_closed_reply(navigation, db_session):
    from app.handlers import tickets
    from app.services import support
    from app.db import get_or_create_user
    from app.services.hub import one
    from app.services.ticket_delivery import drain_tickets

    bot, dispatcher, _, session = navigation
    dispatcher.include_router(tickets.router)

    async def click(data):
        await dispatcher.feed_update(
            bot, Update(update_id=len(session.methods) + 1, callback_query=clicked(bot, data))
        )

    await click("nav:action:feedback")
    await click("tt:new")
    categories = session.methods[-1].reply_markup.inline_keyboard
    assert {row[0].callback_data for row in categories} >= {
        "tt:create:" + key for key in support.CATEGORIES
    }
    await click("tt:create:predictions")
    prompt = user_message(bot, "prompt").model_copy(
        update={"message_id": len(session.methods), "from_user": BOT_AUTHOR}
    )
    await dispatcher.feed_update(bot, Update(update_id=22, message=user_message(bot, "ordinary")))
    msg = user_message(bot, "question").model_copy(update={"reply_to_message": prompt})
    await dispatcher.feed_update(bot, Update(update_id=23, message=msg))
    confirm = session.methods[-1].reply_markup.inline_keyboard[0][0].callback_data
    assert confirm.startswith("tt:confirm:")
    assert not await one(db_session.conn, "SELECT 1 FROM tickets")
    await click(confirm)
    uid = await get_or_create_user(ACTOR.id)
    first = (await support.inbox(uid))["items"][0]
    assert first["category"] == "predictions"
    second = await support.submit(uid, "second", body="separate ticket", category="data")
    await click("tt:post:0:" + str(first["id"]))
    reply_id = len(session.methods)
    await click("tt:post:0:" + str(second))
    old = user_message(bot, "prompt").model_copy(update={"message_id": reply_id, "from_user": BOT_AUTHOR})
    additional = user_message(bot, "follow-up").model_copy(
        update={"message_id": 42, "reply_to_message": old}
    )
    await dispatcher.feed_update(bot, Update(update_id=43, message=additional))
    await click(session.methods[-1].reply_markup.inline_keyboard[0][0].callback_data)
    assert len((await support.thread(uid, first["id"]))["posts"]) == 2
    assert len((await support.thread(uid, second))["posts"]) == 1
    admin = await get_or_create_user(100000001)
    await support.submit(admin, "response", tid=first["id"], staff=True, body="answer", revision=2)
    await drain_tickets(bot)
    assert any(
        isinstance(m, SendMessage) and m.chat_id == ACTOR.id and m.text.endswith("answer")
        for m in session.methods
    )
    await support.submit(admin, "close", tid=first["id"], staff=True, action="close", revision=3)
    await dispatcher.feed_update(
        bot, Update(update_id=44, message=additional.model_copy(update={"message_id": 45}))
    )
    assert not await one(db_session.conn, "SELECT 1 FROM ticket_drafts")
    assert (await support.thread(uid, first["id"]))["ticket"]["state"] == "closed"
