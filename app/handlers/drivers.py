from app.utils.localized_text import bot_text
import asyncio
import math
from datetime import datetime

from aiogram import Router, F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramNetworkError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import (
    Message,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    CallbackQuery,
    BufferedInputFile,
)

from app.db import get_favorite_drivers
from app.f1_data import (
    get_driver_standings_async,
    sort_standings_zero_last,
)
from app.utils.bot_dialogs import close_prompt, read_year, year_reply
from app.utils.default import parse_command_season, validate_f1_year
from app.utils.image_render import create_driver_standings_image
from app.utils.loader import Loader
from app.utils.safe_send import safe_answer_callback

router = Router()


class DriversYearState(StatesGroup):
    year = State()


async def _send_drivers_for_year(message: Message, season: int, telegram_id: int | None = None) -> None:
    async with Loader(message, text=bot_text('⏳ Получаю таблицу пилотов...')) as loader:
        try:
            # Same published season table as teams and the comparison picker.
            # Do not infer the last classification from an elapsed-time guess.
            df = await get_driver_standings_async(season)
        except Exception:
            await message.answer(
                bot_text("❌ Не удалось получить таблицу пилотов.\n"
                "Возможно, сейчас недоступен источник данных. Попробуй ещё раз позже.")
            )
            return

        if df.empty:
            await message.answer(bot_text('❌ Нет данных о пилотах за сезон {{0}}.', f'{season}'))
            return

        df = sort_standings_zero_last(df)

        favorite_codes: set[str] = set()
        if telegram_id is not None:
            try:
                fav_list = await get_favorite_drivers(telegram_id)
                favorite_codes = set(fav_list)
            except Exception:
                favorite_codes = set()

        rows: list[dict] = []

        for row in df.itertuples(index=False):
            pos_raw = getattr(row, "position", None)
            if pos_raw is None or (isinstance(pos_raw, float) and math.isnan(pos_raw)) or str(pos_raw).strip() in ("-", ""):
                position_str = "-"
                position_val = "-"
            else:
                try:
                    position_val = int(float(pos_raw))
                    position_str = f"{position_val:02d}"
                except (TypeError, ValueError):
                    position_str = "-"
                    position_val = "-"

            code = getattr(row, "driverCode", "") or getattr(row, "code", "") or ""
            if not code:
                family = getattr(row, "familyName", "") or ""
                code = family[:3].upper() if family else ""
            if not code and not getattr(row, "familyName", None):
                continue

            points_raw = getattr(row, "points", 0.0)
            if isinstance(points_raw, float) and math.isnan(points_raw):
                points = 0.0
            else:
                try:
                    points = float(points_raw)
                except (TypeError, ValueError):
                    points = 0.0

            given_name = getattr(row, "givenName", "")
            family_name = getattr(row, "familyName", "")
            full_name = f"{given_name} {family_name}".strip()

            rows.append({"pos": position_str, "code": code, "name": full_name or code or str(position_val),
                         "points": f"{points:g}", "team": getattr(row, "constructorName", "") or "",
                         "favorite": code in favorite_codes})

        if not rows:
            await message.answer(
                bot_text('Не удалось отобразить пилотов за {{0}} год (нет корректных данных).', f'{season}')
            )
            return

        title = bot_text('Личный зачёт {{0}}', str(season))
        subtitle = bot_text('Позиции пилотов в чемпионате')

        # Обновляем текст, чтобы пользователь видел прогресс
        await loader.update(bot_text('🎨 Рисую таблицу пилотов...'))

        try:
            img_buf = await asyncio.to_thread(
                create_driver_standings_image, title, subtitle, rows, season=season
            )
        except Exception:
            await message.answer(bot_text("Не удалось сформировать изображение таблицы."))
            return

        # Завершающий статус
        await loader.update(bot_text('📤 Отправляю результат...'))

        img_buf.seek(0)
        photo = BufferedInputFile(
            img_buf.read(),
            filename=f"drivers_standings_{season}.png",
        )

        try:
            # Картинка отправится, и только после этого лоадер сам себя удалит!
            await message.answer_photo(
                photo=photo,
                caption=bot_text('🏁 Личный зачёт пилотов {{0}}', f'{season}'),
            )
        except TelegramNetworkError:
            return


@router.message(Command("drivers"))
async def cmd_drivers(message: Message) -> None:
    season = parse_command_season(message.text)
    telegram_id = message.from_user.id if message.chat.type == ChatType.PRIVATE else None
    await _send_drivers_for_year(message, season, telegram_id=telegram_id)


@router.message(F.text == "🏎 Личный зачет")
async def btn_drivers_ask_year(message: Message, state: FSMContext) -> None:
    current_year = datetime.now().year

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=bot_text('Текущий сезон ({{0}})', f'{current_year}'), callback_data=f"drivers_current_{current_year}",)],
            [InlineKeyboardButton(text=bot_text("❌ Закрыть"), callback_data="close_year:drivers")]
        ]
    )

    await message.answer(
        bot_text("🏁 За какой год показать личный зачет?\n"
        "Напиши год цифрами или нажми кнопку ниже для текущего сезона."),
        reply_markup=kb,
    )
    await state.set_state(DriversYearState.year)


@router.message(DriversYearState.year, year_reply)
async def drivers_year_from_text(message: Message, state: FSMContext):
    year = await read_year(message)
    if year is None:
        return
    error_msg = validate_f1_year(year)
    if error_msg:
        await message.answer(error_msg)
        return

    # Дальше ваш старый код...
    await state.update_data(year=year)
    telegram_id = message.from_user.id if message.chat.type == ChatType.PRIVATE else None
    await _send_drivers_for_year(message, year, telegram_id=telegram_id)
    await state.clear()


@router.callback_query(F.data.startswith("drivers_current_"))
async def drivers_year_current(callback: CallbackQuery, state: FSMContext) -> None:
    if (await state.get_state() or "").startswith("CompareState:"):
        await safe_answer_callback(callback, bot_text("Это старая кнопка личного зачёта. В сравнении выберите сезон под новым сообщением."), show_alert=True)
        return
    await state.clear()
    await safe_answer_callback(callback)
    year_str = callback.data.split("_")[-1]
    try:
        season = int(year_str)
    except ValueError:
        season = datetime.now().year

    if callback.message:
        telegram_id = callback.from_user.id if callback.message.chat.type == ChatType.PRIVATE else None
        await _send_drivers_for_year(callback.message, season, telegram_id=telegram_id)


@router.callback_query(F.data == "close_year:drivers")
async def close_year(callback: CallbackQuery, state: FSMContext):
    await close_prompt(callback, state, DriversYearState.year)
