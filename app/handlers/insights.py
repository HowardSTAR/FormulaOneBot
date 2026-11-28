"""The same archive, driver introductions and recap inside Telegram."""
from app.utils.localized_text import bot_text
import asyncio
import math
from datetime import datetime, timezone
from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.filters.command import CommandObject
from aiogram.types import Message, LinkPreviewOptions, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, BufferedInputFile
from app.f1_data import get_season_schedule_short_async, get_driver_standings_async, get_race_results_async, get_constructor_standings_async
from app.db import get_users_favorites_for_notifications
from app.services.race_report import image_rows, favorites_text
from app.utils.image_render import create_f1_style_classification_image
from app.services.driver_guides import get_driver_guide
from app.services.race_recap import get_race_recap_with_news as get_race_recap, format_recap_telegram
from app.services.race_highlights import personalize_recap
from app.utils.mini_app_links import mini_app_button
from app.utils.activity_status import ActivityStatus
from app.services.race_recap import classified_rows
from app.utils.telegram_presentation import race_card, race_fallback, personal_buttons, send_card, disabled_button

router = Router()
DRIVERS_PER_PAGE = 6


@router.message(Command("history"))
@router.message(F.text == "📈 История сезонов")
async def history(message: Message):
    async with ActivityStatus(message, bot_text("Открываю историю и сравнение сезонов…")):
        keyboard = await _web_button(message, "📈 Открыть историю и сравнение", "/history")
        rows = keyboard.inline_keyboard if keyboard else []
        keyboard = InlineKeyboardMarkup(inline_keyboard=[*rows, [InlineKeyboardButton(text=bot_text("🏎 Справка о пилоте"), callback_data="insights:drivers")]])
        await message.answer(bot_text("📈 <b>История чемпионата</b>\n\nЛичный зачёт с 1950 года, Кубок конструкторов с 1958. "
                         "На сайте можно сравнить до трёх пилотов или команд по сезонам.\n\n"
                         "Нажмите «Открыть историю и сравнение», выберите участников и годы, затем «Показать сравнение».\n"
                         "Познакомиться с пилотом можно по кнопке ниже."),
                         parse_mode="HTML", reply_markup=keyboard)


async def _web_button(message: Message, label: str, path: str, **params):
    if message.chat.type != "private":
        return None
    try:
        return await asyncio.wait_for(mini_app_button(message.bot, label, path, **params), timeout=5)
    except asyncio.TimeoutError:
        return None


@router.message(F.text == "🏎 Справка о пилоте")
async def choose_driver(message: Message):
    async with ActivityStatus(message, bot_text("Загружаю список пилотов…")):
        await _driver_picker(message)


async def _driver_picker(message: Message, page: int = 0, edit: bool = False):
    season = datetime.now(timezone.utc).year
    try:
        frame = await asyncio.wait_for(get_driver_standings_async(season), timeout=30)
    except Exception:
        await message.answer(bot_text("Не удалось загрузить пилотов. Попробуйте кнопку «Справка о пилоте» позже."))
        return
    buttons = [InlineKeyboardButton(text=f"{row['givenName']} {row['familyName']}", callback_data=f"insights:driver:{season}:{row['driverCode']}")
               for _, row in frame.iterrows() if row.get('driverCode')]
    if not buttons:
        await message.answer(bot_text("Список пилотов пока недоступен. Попробуйте позже."))
        return
    pages = math.ceil(len(buttons) / DRIVERS_PER_PAGE)
    page = max(0, min(page, pages - 1))
    selected = buttons[page * DRIVERS_PER_PAGE:(page + 1) * DRIVERS_PER_PAGE]
    rows = [selected[i:i + 2] for i in range(0, len(selected), 2)]
    navigation = []
    if page > 0:
        navigation.append(InlineKeyboardButton(text=bot_text("← Назад"), callback_data=f"insights:drivers:page:{page - 1}"))
    else:
        navigation.append(disabled_button(bot_text("← Назад")))
    if page + 1 < pages:
        navigation.append(InlineKeyboardButton(text=bot_text("Далее →"), callback_data=f"insights:drivers:page:{page + 1}"))
    else:
        navigation.append(disabled_button(bot_text("Далее →")))
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text=bot_text("← Справочник"), callback_data="nav:section:guides")])
    text = bot_text('🏎 О каком пилоте рассказать? Выберите имя.\nСтраница {{0}} из {{1}}.', f'{page + 1}', f'{pages}')
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    if edit:
        from aiogram.exceptions import TelegramBadRequest
        try:
            await message.edit_text(text, reply_markup=keyboard)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                await message.answer(text, reply_markup=keyboard)
    else:
        await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("insights:drivers:page:"))
async def driver_page_callback(callback: CallbackQuery):
    from app.utils.safe_send import safe_answer_callback
    page = (callback.data or "").removeprefix("insights:drivers:page:")
    if not page.isdigit() or len(page) > 2:
        await safe_answer_callback(callback, bot_text("Откройте список пилотов снова."))
        return
    await safe_answer_callback(callback)
    if isinstance(callback.message, Message):
        async with ActivityStatus(callback.message, bot_text("Обновляю список пилотов…")):
            await _driver_picker(callback.message, int(page), edit=True)


@router.callback_query(F.data == "insights:drivers")
async def choose_driver_callback(callback: CallbackQuery):
    await callback.answer()
    if isinstance(callback.message, Message):
        await choose_driver(callback.message)


@router.callback_query(F.data.startswith("insights:driver:"))
async def driver_callback(callback: CallbackQuery):
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    parts = (callback.data or '').split(':')
    if len(parts) != 4 or not parts[2].isdigit() or not 1950 <= int(parts[2]) <= datetime.now(timezone.utc).year:
        await callback.message.answer(bot_text("Выбор устарел. Откройте список пилотов снова."))
        return
    async with ActivityStatus(callback.message, bot_text("Готовлю справку о пилоте…")):
        await _show_driver(callback.message, parts[3], int(parts[2]))


@router.message(Command("driver", "pilot"))
async def driver(message: Message, command: CommandObject):
    arguments = (command.args or "").split()
    if not arguments:
        await choose_driver(message)
        return
    if len(arguments) not in (1, 2):
        await message.answer(bot_text("Пример: /driver ALO или /driver HAM 2008. Код пилота берётся из личного зачёта."))
        return
    try:
        season = int(arguments[1]) if len(arguments) == 2 else datetime.now(timezone.utc).year
        if not 1950 <= season <= datetime.now(timezone.utc).year:
            raise ValueError
    except ValueError:
        await message.answer(bot_text("Укажите год от 1950 до текущего."))
        return
    async with ActivityStatus(message, bot_text("Готовлю справку о пилоте…")):
        await _show_driver(message, arguments[0], season)


async def _show_driver(message: Message, code: str, season: int):
    try:
        frame = await asyncio.wait_for(get_driver_standings_async(season), timeout=30)
    except Exception:
        await message.answer(bot_text("Зачёт временно недоступен. Попробуйте позже."))
        return
    matches = frame[frame["driverCode"].str.upper() == code.upper()] if "driverCode" in frame else frame.iloc[0:0]
    if len(matches) != 1:
        await message.answer(bot_text("Не удалось однозначно найти пилота. Проверьте код и сезон в /drivers."))
        return
    row = matches.iloc[0]
    identifier = str(row.get("driverId", ""))
    guide = get_driver_guide(identifier)
    text = f"🏎 <b>{escape(str(row['givenName']) + ' ' + str(row['familyName']))}</b>\n"
    text += bot_text('Сезон {{0}}: P{{1}}, {{2}} очк.\n\n', f'{season}', f"{row['position']}", f"{row['points']:g}")
    if guide:
        text += bot_text('{{0}}\n\n<b>Характер выступлений</b>\n{{1}}\n\n', f"{escape(bot_text(guide['intro']))}", f"{escape(bot_text(guide['character']))}")
        text += bot_text('<b>На что смотреть</b>\n{{0}}\n\n<a href="{{1}}">Официальная биография F1</a>', f"{escape(bot_text(guide['watch']))}", f"{guide['source']}")
        text += bot_text("\nПодсказка — редакционная; не оценка телеметрии. Биография описывает карьеру, а не только выбранный сезон.")
    else:
        text += bot_text("Подробная биография и статистика доступны в карточке на сайте. Неподтверждённый стиль пилотирования не описываем.")
    keyboard = await _web_button(message, "Карточка и история пилота", "/driver-details", driverId=identifier, season=season)
    rows = keyboard.inline_keyboard if keyboard else []
    keyboard = InlineKeyboardMarkup(inline_keyboard=[*rows, [InlineKeyboardButton(text=bot_text("Выбрать другого пилота"), callback_data="insights:drivers")]])
    await message.answer(text, parse_mode="HTML", reply_markup=keyboard, link_preview_options=LinkPreviewOptions(is_disabled=True))


@router.message(Command("recap"))
@router.message(F.text == "📰 Рекап гонки")
async def recap(message: Message, command: CommandObject | None = None):
    async with ActivityStatus(message, bot_text("Готовлю главное после гонки…")):
        await _show_recap(message, command)


async def _show_recap(message: Message, command: CommandObject | None = None):
    arguments = (command.args or "").split() if command else []
    now = datetime.now(timezone.utc)
    try:
        if arguments:
            if len(arguments) != 2:
                raise ValueError
            season, round_num = map(int, arguments)
            if not 1950 <= season <= now.year or not 1 <= round_num <= 30:
                raise ValueError
        else:
            season, round_num = now.year, None
    except ValueError:
        await message.answer(bot_text("Пример: /recap или /recap 2025 10."))
        return
    try:
        schedule = await asyncio.wait_for(get_season_schedule_short_async(season), timeout=25)
        eligible = []
        for race in schedule or []:
            if not race.get("race_start_utc"):
                continue
            start = datetime.fromisoformat(race["race_start_utc"])
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if start <= now and not race.get("is_cancelled"):
                eligible.append(race)
        event = next((r for r in eligible if r["round"] == round_num), None) if round_num else max(eligible, key=lambda r: r["round"], default=None)
        if not event:
            await message.answer(bot_text("Для этого сезона или этапа гонка ещё не началась по расписанию."))
            return
        round_num = event["round"]
        result = await asyncio.wait_for(get_race_recap(season, round_num), timeout=45)
        try:
            frame = await asyncio.wait_for(get_race_results_async(season, round_num), timeout=10)
            rows = [{"pos": int(row["Position"]), "driver": row.get("FullName") or row["Abbreviation"], "points": row.get("Points", "—")}
                    for row in classified_rows(frame)]
        except Exception:
            rows = []
    except Exception:
        await message.answer(bot_text("Источники временно недоступны. Рекап можно запросить позже — результаты не меняются."))
        return
    body = format_recap_telegram(result) or escape(result["note"])
    title = escape(event.get("event_name", f"Этап {round_num}"))
    text = f"📰 <b>{title} · {season}, этап {round_num}</b>\n\n{body}"
    text += "\n\nИзменения чемпионата — за весь уик-энд."
    if result["status"] == "partial":
        text += " Часть данных чемпионата ещё не подтверждена."
    keyboard = await _web_button(message, "Рекап и результаты", "/race-results", season=season, round=round_num, mode="archive")
    keyboard = personal_buttons(season, round_num, keyboard)
    photo, favorites = None, ''
    selected = (await get_users_favorites_for_notifications()).get(message.chat.id, {}) if message.chat.type == 'private' else {}
    result = personalize_recap(result, selected.get('drivers', []))
    if rows:
        rows = image_rows(frame)
        output = await asyncio.to_thread(create_f1_style_classification_image,
            event_name=event.get('event_name') or f'Этап {round_num}', session_type='RACE CLASSIFICATION', rows=rows, season=season)
        photo = BufferedInputFile(output.getvalue(), filename=f'race-{season}-{round_num}.png')
        # Personal favorites belong only to the caller's private chat.
        if message.chat.type == 'private':
            if selected:
                async def standing(loader):
                    try:
                        return await asyncio.wait_for(loader(season, round_number=round_num), timeout=10)
                    except Exception:
                        return []
                drivers, teams = await asyncio.gather(standing(get_driver_standings_async), standing(get_constructor_standings_async))
                favorites = favorites_text(rows, selected, drivers, teams, round_num=round_num)
    text = race_fallback(event.get('event_name') or f'Этап {round_num}', season, round_num, [], result, favorites=favorites)
    card = race_card(event.get("event_name") or f"Этап {round_num}", season, round_num, rows, result, photo=photo, favorites=favorites)
    await send_card(message.bot, message.chat.id, card, text, reply_markup=keyboard, message_thread_id=message.message_thread_id)
