from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from app.config import get_settings


def create_bot_and_dispatcher() -> tuple[Bot, Dispatcher]:
    settings = get_settings()

    bot = Bot(
        token=settings.bot.token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    # Linking state is durable in PostgreSQL. FSM state may remain process-local,
    # so the bot no longer requires an external Redis service.
    dp = Dispatcher(storage=MemoryStorage())
    from app.middlewares.button_analytics import IncomingButtonAnalytics, OutgoingButtonAnalytics
    bot.session.middleware(OutgoingButtonAnalytics())
    dp.message.outer_middleware(IncomingButtonAnalytics())
    dp.callback_query.outer_middleware(IncomingButtonAnalytics())

    return bot, dp
