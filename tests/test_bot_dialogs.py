"""Regression cases for Telegram updates with fake transport and a temporary PostgreSQL."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import EditMessageText, SendMessage, SendPhoto
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User

from app.db import get_or_create_user, get_user_settings
from app.handlers import predictions, account_link, companion, drivers, favorites, races, settings, start, teams
from app.services import web_notifications
from app.services.companion import save
from app.utils import notifications
from app.utils.bot_calendar import weekend_summary
from app.utils.time_tools import format_race_time

NOW = datetime(2026, 6, 1, 13, tzinfo=timezone.utc)
ACTOR = User(id=777, first_name="Tester", is_bot=False)
AUTHOR = User(id=123456, first_name="Test", username="DemoBot", is_bot=True)


@pytest.fixture
def dialog(db_session, monkeypatch):
    monkeypatch.setattr(settings, "upcoming_for_settings", AsyncMock(return_value=(NOW, [])))
    monkeypatch.setenv("MINI_APP_URL", "https://example.test")
    methods = []
    bot = Bot("123456:LOCAL_TEST")
    bot.me = AsyncMock(return_value=AUTHOR)
    dispatcher = Dispatcher()
    for router in (predictions.router, account_link.router, start.router, companion.router, races.router, drivers.router,
                   teams.router, favorites.router, settings.settings_router):
        dispatcher.include_router(deepcopy(router))
    state = dispatcher.fsm.get_context(bot=bot, chat_id=ACTOR.id, user_id=ACTOR.id)

    async def transport(_bot, method, **kwargs):
        methods.append(method)
        if isinstance(method, (SendMessage, EditMessageText)):
            return Message(message_id=len(methods), date=NOW, chat=Chat(id=method.chat_id, type="private"),
                           text=method.text, from_user=AUTHOR, reply_markup=method.reply_markup).as_(bot)
        return True

    bot.session = transport

    async def send(value=None, click=False, group=False):
        msg = Message(message_id=7, date=NOW, chat=Chat(id=-11 if group else ACTOR.id,
                      type="supergroup" if group else "private"), from_user=AUTHOR if click else ACTOR,
                      text="menu" if click else value,
                      photo=[PhotoSize(file_id="a", file_unique_id="b", width=1, height=1)] if value is None else None).as_(bot)
        if click:
            event = CallbackQuery(id="callback", data=value, chat_instance="sandbox",
                                  message=msg, from_user=ACTOR).as_(bot)
            update = Update(update_id=1, callback_query=event)
        else:
            update = Update(update_id=1, message=msg)
        await dispatcher.feed_update(bot, update)
        return methods[-1] if methods else None

    return SimpleNamespace(send=send, methods=methods, state=state)


async def test_telemetry_opens_selected_car_in_private_mini_app(dialog, monkeypatch):
    frame = {"status": "live", "session": {"season": 2027, "round": 3}, "server_time": 1800000000000,
             "drivers": [{"number": 4, "position": 2, "code": "NOR", "name": "Lando Norris",
                          "data": [[1799999994000, 287, 7, 11100, 99, 0, 10],
                                   [1799999999000, 305, 8, 11130, 95, 0, 10]]}]}
    monkeypatch.setattr(races, "current_telemetry", AsyncMock(return_value=frame))
    result = await dialog.send("/telemetry nor")
    assert "287 км/ч" in result.text and "P2" in result.text and "DRS открыта" in result.text
    link = result.reply_markup.inline_keyboard[0][0].web_app.url
    assert "/next-race?" in link and "view=telemetry" in link and "driver=4" in link
    assert (await dialog.send("/telemetry 4", group=True)).reply_markup is None
    assert "укажите код" in (await dialog.send("/telemetry VER")).text


async def test_live_command_refreshes_shared_snapshot(dialog, monkeypatch):
    session = {"event": "Сузука", "kind": "race"}
    fetch = AsyncMock(side_effect=[
        {"session": session, "status": "waiting", "drivers": []},
        {"session": session, "status": "live", "lap": 18,
         "drivers": [{"position": 1, "code": "NOR", "best": 75.1, "gap": None}]},
    ])
    monkeypatch.setattr(races, "current_timing", fetch)
    message = await dialog.send("/live")
    assert "Сузука" in message.text
    button, = message.reply_markup.inline_keyboard[0]
    await dialog.send(button.callback_data, click=True)
    edit, = [method for method in dialog.methods if isinstance(method, EditMessageText)]
    assert "Круг 18" in edit.text and "NOR" in edit.text
    assert fetch.await_count == 2


@pytest.mark.parametrize("section,old_button,heading", [
    ("settings", "settings_race_2026", "Настройки"), ("favorites", "fav_drivers", "Избранное"),
])
async def test_group_settings_are_private_and_start_links_reach_their_menu(dialog, section, old_button, heading):
    result = await dialog.send(f"/{section}", group=True)
    button, = result.reply_markup.inline_keyboard[0]
    assert button.url == f"https://t.me/DemoBot?start={section}"
    assert "Europe" not in result.text and "Напоминать" not in result.text
    await dialog.send(old_button, click=True, group=True)
    assert len(dialog.methods) == 1
    assert heading in (await dialog.send(f"/start {section}")).text


@pytest.mark.parametrize("label,state", [
    ("🏎 Личный зачет", drivers.DriversYearState.year),
    ("🏆 Кубок конструкторов", teams.TeamsYearState.year),
    ("📅 Календарь", races.RacesYearState.year),
])
async def test_year_prompt_handles_photo_close_and_commands(dialog, label, state):
    prompt = await dialog.send(label)
    assert await dialog.state.get_state() == state.state
    for invalid in (None, "²", "9" * 100):
        assert "четырёх цифр" in (await dialog.send(invalid)).text
    await dialog.send(prompt.reply_markup.inline_keyboard[-1][0].callback_data, click=True)
    assert await dialog.state.get_state() is None
    await dialog.send(label)
    assert "Настройки" in (await dialog.send("/settings")).text
    assert await dialog.state.get_state() == settings.SettingsSG.main_menu.state


async def test_recap_toggle_is_reversible_and_never_fetches_a_race(dialog, monkeypatch):
    fetch = AsyncMock()
    monkeypatch.setattr(races, "get_season_schedule_short_async", fetch)
    await dialog.send("/settings")
    await dialog.send("change_sessions", click=True)
    initial = (await get_user_settings(ACTOR.id))["race_recap_enabled"]
    for expected in [not initial, initial]:
        result = await dialog.send("race_recap_toggle", click=True)
        assert "Сохранено" in result.text and "Telegram" in result.text
        assert (await get_user_settings(ACTOR.id))["race_recap_enabled"] == expected
    fetch.assert_not_awaited()


async def test_city_selection_uses_offset_at_the_session_and_rejects_bad_key(dialog):
    await dialog.send("/settings")
    await dialog.send("change_tz", click=True)
    await dialog.send("set_tz:invalid/city", click=True)
    assert (await get_user_settings(ACTOR.id))["timezone"] != "invalid/city"
    await dialog.send("set_tz:Europe/Berlin", click=True)
    tz = (await get_user_settings(ACTOR.id))["timezone"]
    assert tz == "Europe/Berlin"
    assert "15:00 (UTC+2)" in format_race_time("2026-07-05T13:00:00Z", tz)
    assert "14:00 (UTC+1)" in format_race_time("2026-01-05T13:00:00Z", tz)


@pytest.mark.parametrize("channel", ["inbox", "web"])
async def test_skip_then_explicit_channel_joins_history_from_save_only(dialog, db_session, channel):
    uid = await get_or_create_user(ACTOR.id)
    await save(uid, interest="skipped", topics=0, sessions=0)
    await save(await get_or_create_user(999), channel="inbox", topics=1)
    await web_notifications.publish("race-photo:1:1", "Earlier", "Earlier", "/results")
    await dialog.send("/settings")
    await dialog.send("companion:settings", click=True)
    await dialog.send("companion:topics:1", click=True)
    await dialog.send(f"companion:channel:{channel}", click=True)
    confirmation = await dialog.send("companion:save", click=True)
    assert "Сохранено" in confirmation.text
    await web_notifications.publish("race-photo:1:1", "Earlier", "Earlier", "/results")
    await web_notifications.publish("race-photo:1:2", "New", "New", "/results")
    rows = await (await db_session.conn.execute("SELECT title FROM web_notifications WHERE user_id=?", (uid,))).fetchall()
    assert [row[0] for row in rows] == ["New"]


def test_upcoming_summary_shows_only_effective_alerts_and_results_after_finish():
    event = {"round": 1, "event_name": "A&B", "race_start_utc": (NOW + timedelta(days=3)).isoformat(),
             "quali_start_utc": (NOW + timedelta(days=2)).isoformat()}
    prefs = {"timezone": "Europe/Berlin", "notify_before_minutes": [60], "reminder_sessions": 2}
    text, kb = weekend_summary(2026, event, prefs, NOW)
    assert "A&amp;B" in text and "Квалификация" in text and "14:00" in text
    assert [b.text for b in kb.inline_keyboard[0]] == ["Расписание", "Изменить"]
    public, kb = weekend_summary(2026, event, None, NOW)
    assert "⏰" not in public and "Уведомлю" not in public
    _, kb = weekend_summary(2026, event, prefs, NOW + timedelta(days=4))
    assert kb.inline_keyboard[0][0].text == "Результаты"


async def test_selected_future_race_and_quali_never_load_the_previous_round(dialog, monkeypatch):
    events = [{"round": 1, "race_start_utc": "2020-01-01T10:00:00Z"},
              {"round": 2, "race_start_utc": "2099-02-01T10:00:00Z", "event_name": "Selected"}]
    monkeypatch.setattr(races, "get_season_schedule_short_async", AsyncMock(return_value=events))
    race = AsyncMock()
    monkeypatch.setattr(races, "get_race_results_async", race)
    monkeypatch.setattr(races, "get_quali_for_round_async", AsyncMock(return_value=(1, [{}])))
    await dialog.send("race_2026_2", click=True)
    result = [m for m in dialog.methods if isinstance(m, SendMessage)][-1]
    assert "Selected" in result.text and "Напомнить" in [b.text for b in result.reply_markup.inline_keyboard[0]]
    race.assert_not_awaited()
    await dialog.send("quali_2026_2", click=True)
    assert not any(isinstance(m, SendPhoto) for m in dialog.methods)


@pytest.mark.parametrize("verified,expected", [(True, [12.5, 9.0, 0.0]), (False, [None] * 3)])
async def test_exact_round_uses_official_points_or_marks_provisional(dialog, monkeypatch, verified, expected):
    events = [{"round": i, "race_start_utc": f"2020-0{i}-01T10:00:00Z", "event_name": f"GP {i}"} for i in [1, 2]]
    monkeypatch.setattr(races, "get_season_schedule_short_async", AsyncMock(return_value=events))
    mock = AsyncMock(return_value=pd.DataFrame([
        {"Abbreviation": code, "Position": i, "Points": pts if verified else 0, "DataComplete": verified}
        for i, (code, pts) in enumerate(zip(["VER", "NOR", "LEC"], (12.5, 9, 0)), 1)]))
    monkeypatch.setattr(races, "get_race_results_async", mock)
    render = MagicMock(return_value=BytesIO(b"png"))
    monkeypatch.setattr(races, "create_f1_style_classification_image", render)
    await dialog.send("race_2020_1", click=True)
    mock.assert_awaited_once_with(2020, 1)
    assert [row["points"] for row in render.call_args.kwargs["rows"]] == expected
    result = next(m for m in dialog.methods if isinstance(m, SendPhoto))
    assert "GP 1" in result.caption
    assert ("Предварительные" in result.caption) is not verified


async def test_calendar_sends_three_rounds_then_image_on_request(dialog, monkeypatch):
    events = [{"round": i, "event_name": f"Race {i}", "date": f"2099-0{i}-01",
               "is_sprint_weekend": i == 1, "is_cancelled": i == 2} for i in range(1, 5)]
    monkeypatch.setattr(races, "get_season_schedule_short_async", AsyncMock(return_value=events))
    render = MagicMock(return_value=BytesIO(b"png"))
    monkeypatch.setattr(races, "create_season_image", render)
    await dialog.send("/races 2020")
    result = [m for m in dialog.methods if isinstance(m, SendMessage)][-1]
    assert "Спринт" in result.text and "Отмена" in result.text and "Race 4" not in result.text
    assert result.text.count("Race ") == 3
    render.assert_not_called()
    await dialog.send(result.reply_markup.inline_keyboard[0][0].callback_data, click=True)
    render.assert_called_once_with(2020, events)
    assert any(isinstance(m, SendPhoto) for m in dialog.methods)


async def test_only_eligible_subscribers_reach_photo_serialization(db_session, monkeypatch, caplog):
    for uid, channel, topics in [(11, "telegram", 1), (12, "inbox", 16), (13, "web", 16),
                                 (14, "telegram", 16), (15, "telegram", 16)]:
        await save(await get_or_create_user(uid), channel=channel, topics=topics, sound=False)
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO telegram_blocks VALUES(15)")
    assert [u[0] for u in await notifications._subscribers("race-photo:")] == [11]
    monkeypatch.setattr(notifications, "SESSION_RESULTS_MIN_ROWS", 1)
    monkeypatch.setattr(notifications, "web_classification", AsyncMock())
    monkeypatch.setattr(notifications, "safe_send_photo", AsyncMock(return_value=True))
    monkeypatch.setattr(notifications, "create_f1_style_classification_image", lambda **kwargs: BytesIO(b"png"))
    with caplog.at_level("INFO"):
        await notifications._deliver_session_classification(None, 2026, 1, "GP", "Квалификация",
            "QUALIFYING CLASSIFICATION", [{"position": 1, "name": "Verstappen", "code": "VER"}])
    assert [call.args[1] for call in notifications.safe_send_photo.await_args_list] == [14]
    assert "queued=1" in caplog.text and "delivered=" not in caplog.text


async def test_reminder_shortcut_walks_between_session_and_lead_time(dialog):
    await save(await get_or_create_user(ACTOR.id), channel="telegram", sessions=0)
    await dialog.send("reminders:2026_4", click=True)
    assert await dialog.state.get_state() == settings.SettingsSG.choosing_sessions.state
    await dialog.send("session_toggle:4", click=True)
    await dialog.send("change_notify", click=True)
    assert await dialog.state.get_state() == settings.SettingsSG.choosing_notify.state
    saved = await dialog.send("set_not:15", click=True)
    assert "Сохранено" in saved.text and "15" in saved.text
    await dialog.send("back_to_settings", click=True)
    await dialog.send("close_settings", click=True)
    assert await dialog.state.get_state() is None


async def test_share_start_is_not_consumed_as_an_account_link(dialog, monkeypatch):
    from app.services import engagement
    lookup = AsyncMock(side_effect=ValueError("expired"))
    monkeypatch.setattr(engagement, "public_share", lookup)
    result = await dialog.send("/start share_ABCD")
    lookup.assert_awaited_once_with("ABCD")
    assert "Приглашение" in result.text


def test_season_image_and_preliminary_classification_render_in_memory():
    from PIL import Image
    from app.utils.image_render import create_f1_style_classification_image, create_season_image
    events = [{"round": index, "event_name": "Austrian Grand Prix", "date": "2026-07-05",
               "is_sprint_weekend": index % 2, "is_cancelled": index == 2} for index in range(1, 25)]
    rows = [{"pos": 1, "driver": "Test", "driver_code": "TST", "points": None}]
    for payload in (create_season_image(2026, events),
                    create_f1_style_classification_image("Test", "PRELIMINARY RACE CLASSIFICATION", rows, 2026)):
        with Image.open(payload) as image:
            assert image.format == "PNG" and image.width >= 1000
            image.verify()


async def test_driver_timeout_removes_loader_and_allows_retry(dialog, monkeypatch, sample_driver_standings_df):
    import asyncio
    from aiogram.methods import DeleteMessage

    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(season):
        if not started.is_set():
            started.set()
            await release.wait()
            raise TimeoutError
        return sample_driver_standings_df

    monkeypatch.setattr(drivers, "get_driver_standings_async", delayed)
    monkeypatch.setattr(drivers, "create_driver_standings_image", lambda *a, **kw: BytesIO(b"table"))
    request = asyncio.create_task(dialog.send("/drivers 2025"))
    try:
        await asyncio.wait_for(started.wait(), 3)
        assert "Получаю таблицу" in dialog.methods[-1].text
        assert dialog.methods[-1].reply_markup.inline_keyboard[0][0].callback_data.startswith("activity:stop:")
    finally:
        release.set()
        await request
    assert "Не удалось получить таблицу" in dialog.methods[-2].text
    assert isinstance(dialog.methods[-1], DeleteMessage)
    await dialog.send("/drivers 2025")
    assert isinstance(dialog.methods[-2], SendPhoto)
    assert "2025" in dialog.methods[-2].caption
    assert isinstance(dialog.methods[-1], DeleteMessage)


async def test_chat_forecast_with_custom_stake_and_duplicate_confirmation(dialog, monkeypatch):
    from tests.test_prediction_bets import setup, KEY
    from app.db import db
    from app.services import coins, prediction_bets as bets
    uid, _, _ = await setup(monkeypatch, ACTOR.id)
    assert await dialog.send('predict:2032:1', click=True, group=True) is None
    screen = await dialog.send('predict:2032:1', click=True)
    async def click(text):
        nonlocal screen
        buttons = [b for row in screen.reply_markup.inline_keyboard for b in row if b.text.startswith(text)]
        assert buttons, (text,screen.text,[b.text for row in screen.reply_markup.inline_keyboard for b in row])
        button = buttons[0]
        screen = await dialog.send(button.callback_data, click=True)
        return button.callback_data
    await click('VER ×2.50')
    screen = await dialog.send('13')
    assert (await bets.draft(db.conn,uid,KEY))["bets"]["winner_driver"]["stake"]==13
    for item in ['NOR', 'Без ставки', 'PIA', 'LEC', 'HAM', 'VER', 'NOR', 'Далее', 'SAI', 'Без ставки',
                 'Да', 'Без ставки', 'Проверить прогноз']:
        await click(item)
    assert (await coins.balance(db.conn,uid))['balance']==50
    old = await click('Подтвердить')
    assert "Прогноз сохранён" in screen.text
    await dialog.send(old, click=True)
    assert (await coins.balance(db.conn,uid))['balance']==37


async def test_bot_resumes_web_draft_and_places_contest_bet(dialog, monkeypatch, api_client, app_with_overrides):
    from app.api.miniapp_api import get_prediction_user_id
    from app.db import db, get_or_create_user
    from app.services import coins, prediction_service
    from tests.test_prediction_bets import KEY, URL, WAGER, setup
    from tests.test_predictions import prediction_payload

    uid, _, _ = await setup(monkeypatch, ACTOR.id)
    app_with_overrides.dependency_overrides[get_prediction_user_id] = lambda: uid
    target = await get_or_create_user(333)
    await prediction_service.save_prediction_profile(target, 'Blue')
    await prediction_service.save_user_prediction(target, *KEY, prediction_payload())
    draft = {'season': KEY[0], 'round': KEY[1], 'version': 0, 'bets': WAGER, 'picks': prediction_payload()}
    assert (await api_client.post('/api/predictions/draft', json=draft)).status_code == 200
    screen = await dialog.send('/predict')
    for prefix in ['Победитель конкурса', 'Blue ×1.90', '10 TT', 'Проверить прогноз', 'Подтвердить']:
        buttons = [b for row in screen.reply_markup.inline_keyboard for b in row if b.text.startswith(prefix)]
        assert buttons, (screen.text, prefix)
        assert (await coins.balance(db.conn, uid))['balance'] == 50
        screen = await dialog.send(buttons[0].callback_data, click=True)
    assert 'Прогноз сохранён' in screen.text
    data = (await api_client.get(URL)).json()
    assert data['betting']['balance'] == 30
    saved = data['betting']['saved']
    assert saved['winner_driver']['locked'] and not saved['contest']['locked']
    assert saved['contest']['choice'] == str(target)
    assert 'bets' not in data['draft']
