from app.utils.localized_text import BOT_LANGUAGE, bot_text
import asyncio
import math
import re

import pandas as pd
from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Router, F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import (
    Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, BufferedInputFile
)

from app.db import (
    get_favorite_drivers, get_favorite_teams, get_user_settings
)
from app.f1_data import (
    get_season_schedule_short_async, get_weekend_schedule, get_race_results_async,
    get_constructor_standings_async, get_driver_standings_async,
    get_quali_for_round_async,
)
from app.utils.bot_calendar import calendar_preview, weekend_summary
from app.utils.bot_dialogs import close_prompt, read_year, year_reply
from app.utils.default import SESSION_NAME_RU, validate_f1_year
from app.utils.image_render import (
    create_f1_style_classification_image, create_season_image
)
from app.utils.loader import Loader
from app.utils.safe_send import safe_answer_callback
from app.utils.time_tools import telegram_time

from app.services.published_calendar import latest_year
from app.services.race_report import favorites_text
from app.services.race_schedule import build_next_race_payload, last_completed_race
from app.services.reminder_status import parse_utc, session_phase
from app.services.live_timing import current_timing
from app.services.live_telemetry import current_reading, current_telemetry, FRESH_MS
from app.utils.mini_app_links import mini_app_button
from app.services.session_alerts import SESSION_LABELS

router = Router()


class RacesYearState(StatesGroup):
    year = State()


async def _notify_callback_user(callback: CallbackQuery, text: str, show_alert: bool = False) -> None:
    """
    Пытается показать уведомление через callback answer.
    Если query протух, отправляет обычное сообщение в чат как fallback.
    """
    shown = await safe_answer_callback(callback, text, show_alert=show_alert)
    if shown:
        return
    if callback.message:
        try:
            await callback.message.answer(text)
        except Exception:
            pass


async def _send_next_race_message(message: Message, user_id: int | None, season: int | None = None, is_edit: bool = False):
    if message.chat.type != ChatType.PRIVATE:
        user_id = None
    payload = await build_next_race_payload(season, user_id)

    if payload["status"] != "ok":
        text = bot_text('Сезон {{0}} завершен или нет данных.', f"{payload['season']}")
        if is_edit:
            await message.edit_text(text)
        else:
            await message.answer(text)
        return

    events = await get_season_schedule_short_async(payload["season"]) or []
    event = next((r for r in events if r.get("round") == payload["round"]), payload)
    settings = await get_user_settings(user_id) if user_id else None
    text, kb = weekend_summary(payload["season"], event, settings, datetime.now(timezone.utc))

    if is_edit:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    else:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")


def timing_text(board, favorites=()):
    en = BOT_LANGUAGE.get() == "en"
    clock = board.get("session")
    statuses = {
        "live": ("В эфире", "Live"), "stale": ("Данные устарели", "Delayed"),
        "waiting": ("Ждём данные", "Awaiting timing"), "scheduled": ("Следующая сессия", "Up next"),
        "finished": ("Финиш · предварительно", "Finished · provisional"),
        "unavailable": ("Тайминг недоступен", "Timing unavailable"),
        "idle": ("Сейчас нет сессии", "No current session"),
    }
    lines = [f"🏁 <b>{statuses[board['status']][en]}</b>"]
    if clock:
        lines.append(escape(clock["event"]) + " · " + SESSION_LABELS[clock["kind"]][en])
        if board["status"] == "scheduled":
            lines.append(telegram_time(datetime.fromtimestamp(clock["start"], timezone.utc)))
    if board.get("lap"):
        lines.append(("Lap " if en else "Круг ") + str(board["lap"]))
    if board.get("flag"):
        lines.append(escape(board["flag"]))
    if board["drivers"]:
        rows = []
        for driver in board["drivers"]:
            code, best = driver["code"], driver["best"]
            detail = driver["gap"] or "—"
            if clock["kind"] not in ("race", "sprint") and best:
                detail = f"{int(best//60)}:{best%60:06.3f}"
            mark = " ★" if code in favorites else ""
            rows.append(f"{driver['position']:>2}  {code:<4} {detail:>10}{mark}")
        lines.append("<pre>" + escape("\n".join(rows)) + "</pre>")
    if board.get("updated"):
        lines.append(datetime.fromtimestamp(board["updated"], timezone.utc).strftime("%H:%M:%S UTC · OpenF1"))
    return "\n".join(lines)


async def _map_button(message, session, driver=None):
    if message.chat.type != ChatType.PRIVATE or not session or not session.get("round"):
        return None
    title = "Track map and telemetry" if BOT_LANGUAGE.get() == "en" else "Карта и телеметрия"
    return await mini_app_button(message.bot, title, "/next-race", season=session["season"],
                                 round=session["round"], view="telemetry", driver=driver)


@router.message(Command("telemetry"))
async def cmd_telemetry(message: Message):
    en = BOT_LANGUAGE.get() == "en"
    args = message.text.split()
    query = args[1].upper().lstrip("#") if len(args) > 1 else ""
    frame = await current_telemetry()
    drivers = frame["drivers"]
    driver = next((d for d in drivers if not query or query in (d["code"], str(d["number"]))), None)
    sample = current_reading(frame, driver) if driver else None
    if driver is None and drivers:
        text = ("Use /telemetry with a code" if en else "После /telemetry укажите код пилота") + "\n"
        text += " · ".join(d["code"] for d in drivers)
    elif not sample:
        text = "No telemetry available" if en else "Пока нет данных телеметрии"
    else:
        at, speed, gear, rpm, throttle, brake, drs = sample

        def display(value):
            return "—" if value is None else str(value)

        lines = [f'P{driver["position"]} · {driver["code"]} · {driver["name"]}']
        if frame["status"] != "live" or frame["server_time"] - at > FRESH_MS:
            lines.append("Delayed data" if en else "Данные устарели")
        lines.extend([
            f'{display(speed)} {"km/h" if en else "км/ч"} · {"Gear" if en else "Передача"} {"N" if gear == 0 else display(gear)}',
            f'{display(rpm)} {"rpm" if en else "об/мин"} · {"Throttle" if en else "Газ"} {display(throttle)}{"%" if throttle is not None else ""}',
            ("Brake" if en else "Тормоз") + " " + ("—" if brake is None else
                (("on" if en else "нажат") if brake else ("off" if en else "отпущен"))),
            datetime.fromtimestamp(at/1000, timezone.utc).strftime("%H:%M:%S UTC · OpenF1"),
        ])
        if drs in (0, 1, 8, 10, 12, 14):
            lines.insert(-1, "DRS " + (("open" if en else "открыта") if drs >= 10 else ("closed" if en else "закрыта")))
        text = "\n".join(lines)
    keyboard = await _map_button(message, frame.get("session"), driver["number"] if driver else None)
    await message.answer(escape(text), reply_markup=keyboard, parse_mode="HTML")


async def _send_timing(message, user_id, *, replace=False):
    favorites = await get_favorite_drivers(user_id) if message.chat.type == ChatType.PRIVATE and user_id else []
    board = await current_timing()
    text = timing_text(board, favorites)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Refresh" if BOT_LANGUAGE.get() == "en" else "Обновить", callback_data="timing_refresh")]])
    if board["drivers"] and board["status"] != "finished":
        if extra := await _map_button(message, board.get("session")):
            kb.inline_keyboard.extend(extra.inline_keyboard)
    if replace:
        try:
            await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc):
                raise
    else:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(Command("live"))
async def cmd_live(message: Message):
    await _send_timing(message, message.from_user.id if message.from_user else None)


@router.callback_query(F.data.in_({"timing_open", "timing_refresh"}))
async def refresh_live(callback: CallbackQuery):
    await safe_answer_callback(callback)
    if isinstance(callback.message, Message):
        await _send_timing(callback.message, callback.from_user.id, replace=callback.data == "timing_refresh")


@router.message(Command("next_race"))
async def cmd_next_race(message: Message):
    user_id = message.from_user.id if message.chat.type == ChatType.PRIVATE else None
    await _send_next_race_message(message, user_id)


@router.message(F.text == "🏁 Следующая гонка")
async def next_race_btn(message: Message):
    user_id = message.from_user.id if message.chat.type == ChatType.PRIVATE else None
    await _send_next_race_message(message, user_id)


@router.callback_query(F.data.startswith("back_to_race_"))
async def back_to_race(callback: CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    await state.clear()
    try:
        season = int(callback.data.split("_")[-1])
    except:
        season = None

    user_id = callback.from_user.id if callback.message.chat.type == ChatType.PRIVATE else None
    if callback.message and callback.message.photo:
        try:
            await callback.message.delete()
        except Exception:
            pass
        await _send_next_race_message(callback.message, user_id, season, False)
    else:
        await _send_next_race_message(callback.message, user_id, season, True)


@router.callback_query(F.data.startswith("weekend_"))
async def weekend_schedule(callback: CallbackQuery):
    try:
        parts = callback.data.split("_")
        season, round_num = int(parts[1]), int(parts[2])
    except:
        await safe_answer_callback(callback, bot_text("Ошибка данных"))
        return

    await safe_answer_callback(callback)
    sessions = await asyncio.to_thread(get_weekend_schedule, season, round_num)
    if callback.message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        user_tz = "Europe/Moscow"
    else:
        settings = await get_user_settings(callback.from_user.id)
        user_tz = settings.get("timezone", "Europe/Moscow")

    lines = [] if sessions else [bot_text("Нет расписания")]
    for s in sessions or []:
        ru_name = SESSION_NAME_RU.get(s["name"], s["name"])
        # Для расписания в боте используем format_race_time (UTC+X)
        time_str = telegram_time(s.get("utc_iso"), user_tz)
        lines.append(f"• {escape(bot_text(ru_name))}\n  {time_str}")

    text = bot_text('📅 Расписание уикенда (Сезон {{0}}, Этап {{1}}):\n\n', f'{season}', f'{round_num}') + "\n\n".join(lines)

    is_group = callback.message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    kb_rows = [[InlineKeyboardButton(text=bot_text("🔙 Вернуться"), callback_data=f"back_to_race_{season}")]]
    if not is_group:
        if sessions:
            kb_rows.insert(0, [InlineKeyboardButton(
                text="Schedule card" if BOT_LANGUAGE.get() == "en" else "Карточка расписания",
                callback_data=f"schedule_card:{season}:{round_num}",
            )])
        kb_rows.insert(0, [InlineKeyboardButton(text=bot_text("⚙️ Настройки"), callback_data=f"settings_race_{season}")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)

    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.regexp(r"^schedule_card:[0-9]{4}:[0-9]{1,2}$"), F.message.chat.type == "private")
async def weekend_schedule_card(callback: CallbackQuery):
    from app.utils.weekend_card import render_weekend_card

    _, season, round_num = callback.data.split(":")
    season, round_num = int(season), int(round_num)
    await safe_answer_callback(callback)
    sessions = await asyncio.to_thread(get_weekend_schedule, season, round_num)
    if not sessions:
        await callback.message.answer(bot_text("Нет расписания"))
        return
    settings = await get_user_settings(callback.from_user.id)
    try:
        zone = ZoneInfo(settings["timezone"])
    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo("Europe/Moscow")
    events = await get_season_schedule_short_async(season)
    event = next((event for event in events or [] if event.get("round") == round_num), {})
    english = BOT_LANGUAGE.get() == "en"
    name = str(event.get("event_name") or bot_text("Этап {{0}}", str(round_num)))
    try:
        circuit = "Sepang Grand Prix" if "sepang" in str(event.get("location", "")).lower() else name
        photo = await asyncio.to_thread(
            render_weekend_card, bot_text(name), sessions, zone, BOT_LANGUAGE.get(),
            circuit=circuit, location=event.get("location"), round_num=round_num, season=season,
        )
    except (OSError, ValueError, KeyError):
        await callback.message.answer("The schedule card is unavailable." if english else "Карточка расписания недоступна.")
        return
    lines = [f"<b>{escape(name)}</b>"]
    for session in sessions:
        label = session["name"] if english else SESSION_NAME_RU.get(session["name"], session["name"])
        start = parse_utc(session.get("utc_iso"))
        if start:
            local = start.astimezone(zone)
            offset = local.strftime("%z")
            lines.append(f"{escape(label)} · {local:%d.%m, %H:%M} (UTC{offset[:3]}:{offset[3:]})")
    lines.append(escape(str(zone)))
    await callback.message.answer_photo(BufferedInputFile(photo, filename="weekend.png"),
                                        caption="\n".join(lines), parse_mode="HTML", disable_notification=True)


@router.callback_query(F.data.regexp(r"^quali_[0-9]{4}_[0-9]{1,2}$"))
async def quali_callback(callback: CallbackQuery) -> None:
    _, season, requested = callback.data.split("_")
    season, requested = int(season), int(requested)
    async with Loader(callback.message, bot_text('⏳ Загружаю результаты квалификации...')):
        schedule = await get_season_schedule_short_async(season)
        event = next((r for r in schedule or [] if r.get("round") == requested), None)
        if not event:
            await _notify_callback_user(callback, bot_text("Нет расписания"), show_alert=True)
            return
        phase, _ = session_phase(event, "quali", datetime.now(timezone.utc))
        if phase in ("before", "cancelled", "postponed"):
            await _notify_callback_user(callback, bot_text('Данных по квалификации еще нет'), show_alert=True)
            return
        latest_round, results = await get_quali_for_round_async(season, requested, limit=100)
        if latest_round != requested or not results:
            await _notify_callback_user(callback, bot_text('Данных по квалификации еще нет'), show_alert=True)
            return

        event_name = event.get("event_name", "") or bot_text('Этап {{0}}', f'{latest_round:02d}')

        driver_standings = await get_driver_standings_async(season, latest_round)
        code_to_team: dict[str, str] = {}
        if not driver_standings.empty and "driverCode" in driver_standings.columns:
            for row in driver_standings.itertuples(index=False):
                code = str(getattr(row, "driverCode", "") or "").strip().upper()
                team = str(getattr(row, "constructorName", "") or "").strip()
                if code:
                    code_to_team[code] = team

        fav_driver_codes: set[str] = set()
        spoiler = False
        if callback.message.chat.type == ChatType.PRIVATE:
            spoiler = (await get_user_settings(callback.from_user.id)).get("results_spoiler", False)
            fav_driver_codes = {str(c).upper() for c in await get_favorite_drivers(callback.from_user.id)}

        rows_for_image: list[dict] = []
        for r in results:
            code = str(r.get("driver", "") or "").upper()
            name = r.get("name") or r.get("driver", "")
            rows_for_image.append({
                "pos": r["position"],
                "driver": name,
                "team": code_to_team.get(code, ""),
                "gap_or_time": r.get("gap") or r.get("best", "—"),
                "driver_code": code,
            })

        img_buf = await asyncio.to_thread(
            create_f1_style_classification_image,
            event_name=event_name,
            session_type="QUALIFYING CLASSIFICATION",
            rows=rows_for_image,
            season=season,
            favorite_driver_codes=fav_driver_codes,
        )
        photo = BufferedInputFile(img_buf.getvalue(), filename="quali_results.png")

        try:
            await callback.message.delete()
        except Exception:
            pass

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=bot_text("🔙 Вернуться"), callback_data=f"back_to_race_{season}")]
        ])

        await callback.message.answer_photo(
            photo=photo, has_spoiler=bool(spoiler),
            caption=bot_text('⏱ Результаты квалификации. Сезон {{0}}, этап {{1}}.', f'{season}', f'{latest_round}'),
            reply_markup=kb
        )
    await safe_answer_callback(callback)


def _classification_rows(frame):
    """Provisional positions may be shown, but never invent unconfirmed points."""
    provisional = "DataComplete" in frame and not frame["DataComplete"].fillna(False).all()
    rows = []
    for record in frame.to_dict("records"):
        def text(key):
            value = record.get(key)
            return str(value).strip() if value is not None and pd.notna(value) else ""

        code = (text("Abbreviation") or text("DriverNumber")).upper()
        name = text("FullName") or (text("FirstName") + " " + text("LastName")).strip() or code
        if not code or "?" in code or "?" in name:
            return [], True
        try:
            position = int(record.get("Position"))
        except (ValueError, TypeError, OverflowError):
            return [], True
        try:
            points = float(record.get("Points"))
            if not math.isfinite(points):
                provisional = True
        except (ValueError, TypeError, OverflowError):
            provisional = True
            points = None
        rows.append({"pos": position, "driver": name, "driver_code": code, "team": text("TeamName"), "points": points})
    if provisional:
        for row in rows:
            row["points"] = None
    return sorted(rows, key=lambda row: row["pos"]), provisional


@router.callback_query(F.data.regexp(r"^race_[0-9]{4}_[0-9]{1,2}$"))
async def race_callback(callback: CallbackQuery) -> None:
    _, year, *selected = callback.data.split("_")
    season = int(year)
    private = callback.message.chat.type == ChatType.PRIVATE
    async with Loader(callback.message, bot_text("⏳ Загружаю результаты гонки...")):
        schedule = await get_season_schedule_short_async(season) or []
        now = datetime.now(timezone.utc)
        event = (next((r for r in schedule if r.get("round") == int(selected[0])), None)
                 if selected else last_completed_race(schedule, now))
        if not event or event.get("is_testing"):
            await _notify_callback_user(callback, bot_text("Нет расписания"), show_alert=True)
            return

        phase, _ = session_phase(event, "race", now)
        if phase in ("before", "cancelled", "postponed", "unknown"):
            settings = await get_user_settings(callback.from_user.id) if private else None
            text, keyboard = weekend_summary(season, event, settings, now)
            await safe_answer_callback(callback)
            await callback.message.answer(text, reply_markup=keyboard, parse_mode="HTML")
            return

        round_num = event["round"]
        results = await get_race_results_async(season, round_num)
        rows, provisional = _classification_rows(results) if results is not None else ([], True)
        if not rows:
            await _notify_callback_user(callback, bot_text("Результаты обрабатываются. Данные скоро появятся ⏳"), show_alert=True)
            return

        await safe_answer_callback(callback)
        settings = await get_user_settings(callback.from_user.id) if private else {}
        codes = {str(c).upper() for c in await get_favorite_drivers(callback.from_user.id)} if private else set()
        teams = await get_favorite_teams(callback.from_user.id) if private else []
        favorites = ""
        if not provisional and (codes or teams):
            drivers = await get_driver_standings_async(season, round_num) if codes else None
            constructors = await get_constructor_standings_async(season, round_number=round_num) if teams else None
            favorites = favorites_text(rows, {"drivers": sorted(codes), "teams": teams}, drivers, constructors,
                                       round_num=round_num)

        event_name = event.get("event_name") or bot_text("Этап {{0}}", str(round_num))
        img_buf = await asyncio.to_thread(
            create_f1_style_classification_image,
            event_name=event_name,
            session_type="PRELIMINARY RACE CLASSIFICATION" if provisional else "RACE CLASSIFICATION",
            rows=rows, season=season, favorite_driver_codes=codes,
        )
        photo = BufferedInputFile(img_buf.getvalue(), filename="race_results.png")

    english = BOT_LANGUAGE.get() == "en"
    label = "Race results" if english else "Итоги гонки"
    if provisional:
        label = "Provisional positions · points pending" if english else "Предварительные позиции · очки уточняются"
    caption = f"🏁 <b>{label}</b>\n{season} · {round_num:02d} · {escape(str(event_name))}"
    if favorites:
        details = f"\n\n<tg-spoiler>{escape(favorites)}</tg-spoiler>"
        if len((caption + details).encode("utf-16-le")) // 2 <= 1024:
            caption += details
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=bot_text("🔙 Вернуться"), callback_data=f"back_to_race_{season}")]
    ])
    await callback.message.answer_photo(photo=photo, caption=caption, parse_mode="HTML",
                                        has_spoiler=bool(settings.get("results_spoiler")), reply_markup=keyboard)
    try:
        await callback.message.delete()
    except Exception:
        pass


# --- Календарь ---
async def _send_races_for_year(message: Message, season: int, *, user_id=None, full=False) -> None:
    async with Loader(message, bot_text('📅 Загружаю календарь гонок за {{0}} год...', str(season))):
        races = await get_season_schedule_short_async(season)

        if not races:
            await message.answer(bot_text('Нет данных по календарю сезона {{0}}.', f'{season}'))
            return

        if not full:
            tz = "Europe/Moscow"
            if message.chat.type == ChatType.PRIVATE:
                settings = await get_user_settings(user_id or message.from_user.id)
                tz = settings.get("timezone") or tz
            text, keyboard = calendar_preview(season, races, tz, datetime.now(timezone.utc))
            await message.answer(text, reply_markup=keyboard, parse_mode="HTML")
            return
        try:
            img_buf = await asyncio.to_thread(create_season_image, season, races)
        except Exception:
            await message.answer(bot_text("Не удалось сгенерировать календарь."))
            return

        photo = BufferedInputFile(img_buf.getvalue(), filename=f"season_{season}.png")
        caption = f"📅 {'Season calendar' if BOT_LANGUAGE.get() == 'en' else 'Календарь сезона'} · {season}"
        await message.answer_photo(photo=photo, caption=caption, parse_mode="HTML")


@router.callback_query(F.data.regexp(r"^season_image:[0-9]{4}$"))
async def full_calendar(callback: CallbackQuery):
    await safe_answer_callback(callback)
    season = int(callback.data.split(":")[1])
    if 1950 <= season <= latest_year(datetime.now().year):
        await _send_races_for_year(callback.message, season, full=True)


@router.message(Command("races"))
async def cmd_races(message: Message) -> None:
    season = _parse_season_from_text(message.text or "")
    if len((message.text or "").split()) == 1:
        season = latest_year(season)
    elif season != latest_year(datetime.now().year) and (error := validate_f1_year(season)):
        await message.answer(error)
        return
    await _send_races_for_year(message, season)


@router.message(F.text == "📅 Календарь")
async def btn_races_ask_year(message: Message, state: FSMContext) -> None:
    current_year = datetime.now().year
    kb = (InlineKeyboardMarkup
        (inline_keyboard=
    [
        [InlineKeyboardButton(text=bot_text('Текущий сезон ({{0}})', f'{current_year}'), callback_data=f"races_current_{current_year}")],
        [InlineKeyboardButton(text=bot_text("❌ Закрыть"), callback_data="close_calendar")]
    ]))
    if latest_year(current_year) > current_year:
        kb.inline_keyboard.insert(0, [InlineKeyboardButton(
            text=str(current_year + 1), callback_data=f"races_current_{current_year + 1}")])
    await message.answer(bot_text("🗓 Какой год тебя интересует?"), reply_markup=kb)
    await state.set_state(RacesYearState.year)


@router.callback_query(F.data == "close_calendar")
async def btn_close_calendar(callback: CallbackQuery, state: FSMContext):
    await close_prompt(callback, state, RacesYearState.year)


@router.message(RacesYearState.year, year_reply)
async def races_year_from_text(message: Message, state: FSMContext):
    year = await read_year(message)
    if year is None:
        return
    error_msg = None if year == latest_year(datetime.now().year) else validate_f1_year(year)
    if error_msg:
        await message.answer(error_msg)
        return

    await state.update_data(year=year)
    await _send_races_for_year(message, year)
    await state.clear()


@router.callback_query(F.data.startswith("races_current_"))
async def races_year_current(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    try:
        season = int(callback.data.split("_")[-1])
    except:
        season = datetime.now().year
    await safe_answer_callback(callback)
    if callback.message:
        await _send_races_for_year(callback.message, season, user_id=callback.from_user.id)


def _parse_season_from_text(text: str) -> int:
    parts = text.strip().split(maxsplit=1)
    if len(parts) == 2 and re.fullmatch(r"[0-9]{4}", parts[1]):
        return int(parts[1])
    return datetime.now().year
