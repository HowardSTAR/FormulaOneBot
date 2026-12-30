from aiogram import Router, F
from aiogram.filters import CommandStart
from aiogram.types import Message
from aiogram.fsm.context import FSMContext

from app.db import get_or_create_user
from app.services.language import Language, get_language
from app.utils.bot_language import language_keyboard
from app.utils.bot_menu import main_keyboard
from app.utils.localized_text import bot_text

router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    if message.chat.type != "private":
        await message.answer(bot_text("В группе используйте /f1. Полное меню TurboTears доступно в личном чате с ботом."))
        return
    await state.clear()
    user_id = await get_or_create_user(message.from_user.id)
    parts = (getattr(message, "text", None) or getattr(message, "caption", None) or "").split(maxsplit=1)
    argument = parts[1].strip() if len(parts) == 2 else ""
    if argument == "settings":
        from app.handlers.settings import cmd_settings
        return await cmd_settings(message, state)
    if argument == "favorites":
        from app.handlers.favorites import cmd_favorites
        return await cmd_favorites(message)
    if argument.startswith('share_'):
        from app.services.engagement import arrival, public_share
        from app.utils.mini_app_links import mini_app_button
        token = argument[6:]
        try:
            card = await public_share(token)
            await arrival(user_id, token)
            keyboard = await mini_app_button(message.bot, card['cta'], f'/share/{token}')
            hint = bot_text("Откройте карточку и выберите, участвовать ли.")
            await message.answer(f"{card['title']}\n{card['headline']}\n\n{hint}", reply_markup=keyboard, parse_mode=None)
        except ValueError:
            await message.answer(bot_text('Приглашение истекло или отозвано. Откройте TurboTears, чтобы начать своё соревнование.'))
        return

    language = await get_language(user_id)
    if language is None:
        await message.answer(
            "🏁 <b>Добро пожаловать в TurboTears!</b>\nВыберите язык.\n\n"
            "🏁 <b>Welcome to TurboTears!</b>\nChoose your language.",
            reply_markup=language_keyboard(welcome=True),
            parse_mode="HTML",
        )
        return
    await welcome_or_setup(message, state, user_id, language)


async def welcome_or_setup(message: Message, state: FSMContext, user_id: int, language: Language):
    from app.handlers.companion import begin
    from app.services.companion import preferences
    current = await preferences(user_id)
    if current and not current["companion_interest"]:
        await begin(message, state, user_id, language)
    else:
        await send_welcome(message, language)


async def send_welcome(message: Message, language: Language):
    text = ("Open <b>Race weekend</b> for the next session. The Mini App has the full calendar, results and leagues."
            if language == "en" else "В <b>Уик-энде</b> — ближайшая сессия. В Mini App — весь календарь, результаты и лиги.")
    await message.answer(text, reply_markup=main_keyboard(language), parse_mode="HTML")


@router.message(F.text == '🤝 С друзьями')
async def community_button(message: Message):
    from app.utils.mini_app_links import mini_app_button
    keyboard = await mini_app_button(message.bot, bot_text('Открыть соревнования и приглашения'), '/community')
    await message.answer(bot_text('Пригласите друзей в лигу, предложите побить ваше время или участвуйте в трассе недели. Достижения не добавляют очков в прогнозах.'), reply_markup=keyboard)
