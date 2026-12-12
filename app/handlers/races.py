from app.utils.localized_text import BOT_LANGUAGE, bot_text
import asyncio

import pandas as pd
from collections import defaultdict
from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Router, F
from aiogram.enums import ChatType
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
    get_quali_for_round_async, _get_latest_quali_async,
    points_for_race_position,
)
from app.utils.default import SESSION_NAME_RU, validate_f1_year
from app.utils.image_render import (
    create_f1_style_classification_image, create_season_image
)
from app.utils.loader import Loader
from app.utils.safe_send import safe_answer_callback
from app.utils.time_tools import telegram_time

from app.services.published_calendar import latest_year
from app.services.race_schedule import (
    build_next_race_payload, last_completed_race, should_reset_previous_results,
)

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


async def _send_next_race_message(message: Message, user_id: int, season: int | None = None, is_edit: bool = False):
    payload = await build_next_race_payload(season, user_id)

    if payload["status"] != "ok":
        text = bot_text('Сезон {{0}} завершен или нет данных.', f"{payload['season']}")
        if is_edit:
            await message.edit_text(text)
        else:
            await message.answer(text)
        return

    time_block = (bot_text("\n⏰ Старт гонки: {{0}}\n", telegram_time(payload['race_start_utc'], fallback=payload['local']))
                  + bot_text("До старта: {{0}}", telegram_time(payload['race_start_utc'], relative=True))) if payload['local'] else f"📅 {payload['date']}"

    text = (
        bot_text('🗓 Ближайший этап сезона {{0}}:\n\n{{1}}. {{2}}\n📍 {{3}}, {{4}}\n{{5}}\n\nУведомлю о результатах после финиша.', f"{payload['season']}", f"{payload['round']:02d}", f"{payload['event_name']}", f"{payload['country']}", f"{payload['location']}", f'{time_block}')
    )

    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    keyboard = [
        [InlineKeyboardButton(text=bot_text("📅 Расписание уикенда"),
                              callback_data=f"weekend_{payload['season']}_{payload['round']}", style="primary")],
        [InlineKeyboardButton(text=bot_text("⏱ Квалификация"), callback_data=f"quali_{payload['season']}_{payload['round']}"),
         InlineKeyboardButton(text=bot_text("🏁 Гонка"), callback_data=f"race_{payload['season']}_{payload['round']}")],
        [InlineKeyboardButton(text=bot_text("❌ Закрыть"), callback_data="close_menu")],
    ]
    if not is_group:
        keyboard[-1].append(InlineKeyboardButton(text=bot_text("⚙️ Настройки"), callback_data=f"settings_race_{payload['season']}"))
    kb = InlineKeyboardMarkup(inline_keyboard=keyboard)

    if is_edit:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    else:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")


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

    sessions = await asyncio.to_thread(get_weekend_schedule, season, round_num)
    if callback.message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        user_tz = "Europe/Moscow"
    else:
        settings = await get_user_settings(callback.from_user.id)
        user_tz = settings.get("timezone", "Europe/Moscow")

    lines = []
    for s in sessions:
        ru_name = SESSION_NAME_RU.get(s["name"], s["name"])
        # Для расписания в боте используем format_race_time (UTC+X)
        time_str = telegram_time(s.get("utc_iso"), user_tz)
        lines.append(f"• {bot_text(ru_name)}\n  {time_str}")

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
    await safe_answer_callback(callback)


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
    except (KeyError, ZoneInfoNotFoundError):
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
        local = datetime.fromisoformat(session["utc_iso"]).astimezone(zone)
        lines.append(f"{escape(label)} · {local:%d.%m, %H:%M}")
    lines.append(escape(str(zone)))
    await callback.message.answer_photo(BufferedInputFile(photo, filename="weekend.png"),
                                        caption="\n".join(lines), parse_mode="HTML", disable_notification=True)


@router.callback_query(F.data.startswith("quali_"))
async def quali_callback(callback: CallbackQuery) -> None:
    try:
        parts = callback.data.split("_")
        season = int(parts[1])
        round_from_btn = int(parts[2]) if len(parts) > 2 else None
    except Exception:
        season = datetime.now().year
        round_from_btn = None

    async with Loader(callback.message, bot_text('⏳ Загружаю результаты квалификации...')):
        # Сначала пробуем квалификацию именно этого этапа (по кнопке), затем «последнюю»
        if round_from_btn is not None:
            latest_round, results = await get_quali_for_round_async(season, round_from_btn, limit=100)
        else:
            latest_round, results = None, []

        schedule = await get_season_schedule_short_async(season)
        now = datetime.now(timezone.utc)

        if round_from_btn is not None and not results:
            target_round = next((r for r in (schedule or []) if r.get("round") == round_from_btn), None)
            qutc = (target_round or {}).get("quali_start_utc")
            if qutc:
                try:
                    qdt = datetime.fromisoformat(qutc)
                    if qdt.tzinfo is None:
                        qdt = qdt.replace(tzinfo=timezone.utc)
                    if now < qdt:
                        await _notify_callback_user(callback, bot_text('Квалификация еще не прошла'), show_alert=True)
                        return
                except Exception:
                    pass

        if not results:
            latest_round, results = await _get_latest_quali_async(season, limit=100)

        if not latest_round or not results:
            await _notify_callback_user(callback, bot_text('Квалификация еще не прошла'), show_alert=True)
            return

        if should_reset_previous_results(schedule or [], now, latest_round):
            await _notify_callback_user(callback, bot_text('Данных по квалификации еще нет'), show_alert=True)
            return

        race_info = next((r for r in (schedule or []) if r.get("round") == latest_round), None)
        event_name = (race_info or {}).get("event_name", "") or bot_text('Этап {{0}}', f'{latest_round:02d}')

        driver_standings = await get_driver_standings_async(season, latest_round)
        code_to_team: dict[str, str] = {}
        if not driver_standings.empty and "driverCode" in driver_standings.columns:
            for row in driver_standings.itertuples(index=False):
                code = str(getattr(row, "driverCode", "") or "").strip().upper()
                team = str(getattr(row, "constructorName", "") or "").strip()
                if code:
                    code_to_team[code] = team

        fav_driver_codes: set[str] = set()
        if callback.message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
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
            photo=photo,
            caption=bot_text('⏱ Результаты квалификации. Сезон {{0}}, этап {{1}}.', f'{season}', f'{latest_round}'),
            reply_markup=kb
        )
    await safe_answer_callback(callback)


@router.callback_query(F.data.startswith("race_"))
async def race_callback(callback: CallbackQuery) -> None:
    try:
        parts = callback.data.split("_")
        season = int(parts[1])
    except Exception:
        season = datetime.now().year

    async with Loader(callback.message, bot_text('⏳ Загружаю результаты гонки...')):
        schedule = await get_season_schedule_short_async(season)
        if not schedule:
            await _notify_callback_user(callback, bot_text('Нет расписания'), show_alert=True)
            return

        now = datetime.now(timezone.utc)
        race_info = last_completed_race(schedule, now)
        if race_info is None:
            await _notify_callback_user(callback, bot_text('Гонка еще не прошла'), show_alert=True)
            return

        last_round = race_info["round"]
        if should_reset_previous_results(schedule, now, last_round):
            await _notify_callback_user(callback, bot_text('Данных по гонке еще нет'), show_alert=True)
            return

        race_results = await get_race_results_async(season, last_round)
        if race_results is None or race_results.empty:
            await _notify_callback_user(callback, bot_text('Этап еще не прошел'), show_alert=True)
            return

        constructor_standings = await get_constructor_standings_async(season, round_number=last_round)

        if callback.message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
            fav_drivers = []
            fav_teams = []
        else:
            fav_drivers = await get_favorite_drivers(callback.from_user.id)
            fav_teams = await get_favorite_teams(callback.from_user.id)

        fav_driver_codes = {str(c).upper() for c in fav_drivers}

        # --- ОФОРМЛЕНИЕ ---
        df = race_results
        if "Position" in df.columns:
            df = df.sort_values("Position")

        data_incomplete = False
        for row in df.itertuples(index=False):
            code = getattr(row, "Abbreviation", "") or getattr(row, "DriverNumber", "?")
            given = getattr(row, "FirstName", "") or ""
            family = getattr(row, "LastName", "") or ""
            full = f"{given} {family}".strip() or code
            if code == "?" or "?" in str(full):
                data_incomplete = True
                break
        if data_incomplete:
            await _notify_callback_user(callback, bot_text('Результаты обрабатываются. Данные скоро появятся ⏳'), show_alert=True)
            return

        driver_standings = await get_driver_standings_async(season, last_round)
        code_to_team: dict[str, str] = {}
        if not driver_standings.empty and "driverCode" in driver_standings.columns:
            for row in driver_standings.itertuples(index=False):
                c = str(getattr(row, "driverCode", "") or "").strip().upper()
                team = str(getattr(row, "constructorName", "") or "").strip()
                if c:
                    code_to_team[c] = team

        min_time_sec: float | None = None
        time_secs: list[float] = []
        has_time = "Time" in df.columns
        if has_time:
            for row in df.itertuples(index=False):
                t = getattr(row, "Time", None)
                if t is not None and pd.notna(t):
                    try:
                        sec = pd.to_timedelta(t).total_seconds()
                        if sec > 0:
                            time_secs.append(sec)
                    except Exception:
                        pass
            min_time_sec = min(time_secs) if time_secs else None

        rows_for_image: list[dict] = []
        for row in df.itertuples(index=False):
            pos = getattr(row, "Position", None)
            if pos is None:
                continue
            try:
                pos_int = int(pos)
            except Exception:
                continue

            code = getattr(row, "Abbreviation", None) or getattr(row, "DriverNumber", "?")
            given = getattr(row, "FirstName", "") or ""
            family = getattr(row, "LastName", "") or ""
            full_name = f"{given} {family}".strip() or code
            team = getattr(row, "TeamName", None) or code_to_team.get(str(code or "").upper(), "")

            gap_str = "-"
            if has_time and min_time_sec is not None:
                t = getattr(row, "Time", None)
                if t is not None and pd.notna(t):
                    try:
                        sec = pd.to_timedelta(t).total_seconds()
                        if sec > 0:
                            if sec <= min_time_sec:
                                h = int(sec // 3600)
                                m = int((sec % 3600) // 60)
                                s = sec % 60
                                if h > 0:
                                    gap_str = f"{h}:{m:02d}:{s:05.2f}"
                                else:
                                    gap_str = f"{m}:{s:05.2f}"
                            else:
                                gap_str = f"+{sec - min_time_sec:.3f}"
                    except Exception:
                        pass

            pts_val = getattr(row, "Points", None)
            pts = int(float(pts_val)) if pts_val is not None and pd.notna(pts_val) else 0
            if pts == 0:
                pts = points_for_race_position(pos_int)

            rows_for_image.append({
                "pos": pos_int,
                "driver": full_name,
                "team": team or "",
                "gap_or_time": gap_str,
                "points": pts,
                "driver_code": str(code or "").strip().upper(),
            })

        if not rows_for_image:
            if callback.message:
                await callback.message.answer(bot_text("Пока нет данных по результатам гонки 🤔"))
            await safe_answer_callback(callback)
            return

        await safe_answer_callback(callback)

        event_name = (race_info or {}).get("event_name", "") or bot_text('Этап {{0}}', f'{last_round:02d}')

        img_buf = await asyncio.to_thread(
            create_f1_style_classification_image,
            event_name=event_name,
            session_type="RACE CLASSIFICATION",
            rows=rows_for_image,
            season=season,
            favorite_driver_codes=fav_driver_codes,
        )

        photo = BufferedInputFile(
            img_buf.getvalue(),
            filename="race_results.png",
        )

    fav_block = ""
    fav_driver_lines: list[str] = []
    for r in rows_for_image:
        code = str(r.get("driver_code", "") or "").strip().upper()
        if code and code in fav_driver_codes:
            pos = r.get("pos", "?")
            pts = r.get("points", 0)
            fav_driver_lines.append(bot_text('• {{0}}: P{{1}} (+{{2}} очк.)', str(code), str(pos), str(pts)))
    if fav_driver_lines:
        fav_block = bot_text('⭐️ Твои избранные пилоты:\n<tg-spoiler>') + "\n".join(fav_driver_lines) + "</tg-spoiler>"

    if fav_teams:
        constructor_results_by_name: dict[str, list] = defaultdict(list)
        for row in race_results.itertuples(index=False):
            team_name = getattr(row, "TeamName", None)
            if team_name:
                constructor_results_by_name[team_name].append(row)

        constructor_standings_by_name = {}
        if constructor_standings is not None and not constructor_standings.empty:
            for row in constructor_standings.itertuples(index=False):
                team_name = getattr(row, "constructorName", None)
                if team_name:
                    constructor_standings_by_name[team_name] = row

        fav_lines: list[str] = []

        fav_lines.append(bot_text('🏎 Твои избранные команды:\n'))
        for team_name in fav_teams:
            team_rows = constructor_results_by_name.get(team_name)

            if team_rows is None:
                tn_lower = team_name.lower()
                for key, rows in constructor_results_by_name.items():
                    key_lower = key.lower()
                    if tn_lower in key_lower or key_lower in tn_lower:
                        team_rows = rows
                        break

            standings_row = constructor_standings_by_name.get(team_name)

            if (not team_rows) and standings_row is None:
                continue

            primary = None
            secondary = None
            if team_rows:
                valid_rows = []
                for r in team_rows:
                    pos = getattr(r, "Position", None)
                    try:
                        pos_val = int(float(pos))
                    except (TypeError, ValueError):
                        continue
                    valid_rows.append((pos_val, r))

                valid_rows.sort(key=lambda x: x[0])

                if valid_rows:
                    primary = valid_rows[0][1]
                if len(valid_rows) > 1:
                    secondary = valid_rows[1][1]

            team_race_pts = None
            if team_rows:
                total = 0.0
                has_pts = False
                for r in team_rows:
                    pts = getattr(r, "Points", None)
                    try:
                        total += float(pts)
                        has_pts = True
                    except (TypeError, ValueError):
                        continue
                if has_pts:
                    team_race_pts = int(total)

            total_pts = None
            if standings_row is not None:
                try:
                    total_pts = int(float(getattr(standings_row, "points", 0)))
                except (TypeError, ValueError):
                    total_pts = None

            part = f"\n• {team_name}\n"
            detail_lines = []

            def _format_driver_info(row):
                if row is None:
                    return None
                code = getattr(row, "Abbreviation", None) or getattr(row, "DriverNumber", "?")
                given = getattr(row, "FirstName", "") or ""
                family = getattr(row, "LastName", "") or ""
                full_name = f"{given} {family}".strip() or code
                pos = getattr(row, "Position", None)
                try:
                    pos_int = int(float(pos))
                except (TypeError, ValueError):
                    pos_int = None
                if pos_int is None:
                    return None
                return pos_int, code, full_name

            info1 = _format_driver_info(primary)
            info2 = _format_driver_info(secondary)

            if info1:
                pos1, code1, full1 = info1
                detail_lines.append(bot_text('<i>Лучшая машина:</i> P{{0}} — {{1}} ({{2}})', str(pos1), str(code1), str(full1)))
            if info2:
                pos2, code2, full2 = info2
                detail_lines.append(bot_text('<i>Вторая машина:</i> P{{0}} — {{1}} ({{2}})', str(pos2), str(code2), str(full2)))

            if team_race_pts is not None:
                detail_lines.append(bot_text('<i>Команда набрала</i> {{0}} очк.', str(team_race_pts)))
            if total_pts is not None:
                detail_lines.append(bot_text('<i>Всего в чемпионате:</i> {{0}}', str(total_pts)))

            if detail_lines:
                details_text = ";\n".join(detail_lines)
                part += f"<span class=\"tg-spoiler\">{details_text}</span>"

            fav_lines.append(part + "\n")

        if fav_lines:
            teams_block = "──────────\n\n" + "".join(fav_lines)
            fav_block = (fav_block + "\n\n" + teams_block) if fav_block else teams_block

    caption = bot_text("🏁 Результаты последней гонки (таблица на картинке).")
    if fav_block:
        caption += "\n\n" + fav_block

    if callback.message:
        try:
            await callback.message.delete()
        except Exception:
            pass
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=bot_text("🔙 Вернуться"), callback_data=f"back_to_race_{season}")]
        ])
        user_settings = await get_user_settings(callback.from_user.id)
        await callback.message.answer_photo(
            photo=photo,
            caption=caption,
            parse_mode="HTML",
            has_spoiler=bool(user_settings.get("results_spoiler")),
            reply_markup=kb
        )


# --- Календарь ---
async def _send_races_for_year(message: Message, season: int) -> None:
    async with Loader(message, bot_text('📅 Загружаю календарь гонок за {{0}} год...', str(season))):
        races = await get_season_schedule_short_async(season)

        if not races:
            await message.answer(bot_text('Нет данных по календарю сезона {{0}}.', f'{season}'))
            return

        try:
            img_buf = await asyncio.to_thread(create_season_image, season, races)
        except Exception:
            await message.answer(bot_text("Не удалось сгенерировать календарь."))
            return

        photo = BufferedInputFile(img_buf.getvalue(), filename=f"season_{season}.png")
        caption = bot_text('📅 Календарь сезона {{0}}\n\n🟥 — гонка уже прошла\n🟩 — предстоящие гонки', f'{season}')

        await message.answer_photo(photo=photo, caption=caption, parse_mode="HTML")


@router.message(Command("races"))
async def cmd_races(message: Message) -> None:
    season = _parse_season_from_text(message.text or "")
    if len((message.text or "").split()) == 1:
        season = latest_year(season)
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
    await state.clear()
    try:
        await callback.message.delete()
    except Exception:
        pass


@router.message(RacesYearState.year)
async def races_year_from_text(message: Message, state: FSMContext):
    if not message.text.isdigit():
        await message.answer(bot_text("Пожалуйста, введите год числом."))
        return

    year = int(message.text)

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
    if callback.message: await _send_races_for_year(callback.message, season)
    await safe_answer_callback(callback)


def _parse_season_from_text(text: str) -> int:
    parts = text.strip().split(maxsplit=1)
    if len(parts) == 2 and parts[1].isdigit(): return int(parts[1])
    return datetime.now().year
