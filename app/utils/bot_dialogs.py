"""Small reusable guards for private Telegram menus and season prompts."""
import re

from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.deep_linking import create_start_link

from app.utils.localized_text import BOT_LANGUAGE
from app.utils.safe_send import safe_answer_callback


async def open_privately(message: Message, section: str) -> None:
    english = BOT_LANGUAGE.get() == "en"
    label = {
        "settings": ("Открыть настройки в боте", "Open settings in the bot"),
        "favorites": ("Открыть избранное в боте", "Open favorites in the bot"),
    }[section][int(english)]
    try:
        url = await create_start_link(message.bot, section)
    except TelegramAPIError:
        await message.answer(f"Send /{section} in a private chat." if english else
                             f"Отправьте /{section} в личном чате с ботом.")
        return
    await message.answer(
        "This menu is private." if english else "Это меню доступно в личном чате.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, url=url)]]),
    )


async def year_reply(message: Message, state: FSMContext) -> bool:
    """Let commands reach routers registered after the year prompt."""
    if (message.text or message.caption or "").lstrip().startswith("/"):
        await state.clear()
        return False
    return True


async def read_year(message: Message) -> int | None:
    value = (message.text or "").strip()
    if re.fullmatch(r"[0-9]{4}", value):
        return int(value)
    await message.answer(
        "Send a four-digit year as text, for example 2007. Use /cancel to stop."
        if BOT_LANGUAGE.get() == "en" else
        "Отправьте год текстом из четырёх цифр, например 2007. Для отмены нажмите /cancel."
    )
    return None


async def close_prompt(callback: CallbackQuery, state: FSMContext, *states) -> None:
    await safe_answer_callback(callback)
    if await state.get_state() in {item.state for item in states}:
        await state.clear()
    await callback.message.delete()
