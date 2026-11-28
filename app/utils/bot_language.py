from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.db import db
from app.services.language import Language


async def telegram_language(telegram_id: int) -> Language | None:
    await db.connect()
    async with db.conn.execute("SELECT language FROM users WHERE telegram_id = ?", (telegram_id,)) as cursor:
        row = await cursor.fetchone()
    return row["language"] if row is not None else None


def language_keyboard(*, welcome: bool = False) -> InlineKeyboardMarkup:
    prefix = "language:welcome:" if welcome else "language:settings:"
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="RU", callback_data=f"{prefix}ru"),
        InlineKeyboardButton(text="EN", callback_data=f"{prefix}en"),
    ]])
