from aiogram import BaseMiddleware

from app.utils.bot_language import telegram_language
from app.utils.localized_text import BOT_LANGUAGE


class LanguageMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        sender = data.get("event_from_user")
        chat = data.get("event_chat")
        language = "ru"
        if sender and not sender.is_bot:
            if chat and chat.type == "private":
                language = await telegram_language(sender.id) or "ru"
            elif (sender.language_code or "").split("-", 1)[0].lower() == "en":
                language = "en"
        token = BOT_LANGUAGE.set(language)
        try:
            return await handler(event, data)
        finally:
            BOT_LANGUAGE.reset(token)
