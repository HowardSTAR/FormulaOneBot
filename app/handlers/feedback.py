from app.utils.localized_text import bot_text
import logging

from aiogram import Router, types, F, Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, Message
from app.admin_config import get_primary_admin_telegram_id
from app.utils.safe_send import safe_answer_callback

router = Router()
logger = logging.getLogger(__name__)


# --- Состояния FSM ---
class FeedbackState(StatesGroup):
    waiting_for_message = State()


# --- 1. Вход в режим обратной связи ---
@router.message(F.text == "📩 Связь с админом")
async def cmd_feedback(message: Message, state: FSMContext):
    await state.clear()
    from app.services.hub import enabled
    if enabled('tickets'):
        from app.handlers.tickets import menu
        return await menu(message)

    # Кнопка отмены (inline)
    cancel_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=bot_text("❌ Отмена"), callback_data="cancel_feedback")]
    ])

    await message.answer(
        bot_text("✍️ <b>Напишите ваше сообщение, вопрос или предложение.</b>\n\n"
        "Вы можете прикрепить <b>фото</b> или <b>видео</b>.\n"
        "Я перешлю это администратору."),
        reply_markup=cancel_kb, parse_mode="HTML"
    )
    await state.set_state(FeedbackState.waiting_for_message)


# --- 2. Обработка кнопки "Отмена" ---
@router.callback_query(F.data == "cancel_feedback")
async def cancel_feedback(callback: types.CallbackQuery, state: FSMContext):
    current_state = await state.get_state()
    if current_state is None:
        await safe_answer_callback(callback)
        return

    await state.clear()
    await callback.message.edit_text(bot_text("🚫 Отправка сообщения отменена."))
    await safe_answer_callback(callback)


# --- 3. Получение сообщения и отправка админу ---
@router.message(FeedbackState.waiting_for_message)
async def process_feedback_message(message: Message, state: FSMContext, bot: Bot):
    # Проверяем, что это поддерживаемый тип контента
    if not (message.text or message.photo or message.video or message.caption):
        await message.answer(bot_text("Пожалуйста, отправьте текст, фото или видео."))
        return

    try:
        admin_id = get_primary_admin_telegram_id()
        if admin_id is None:
            raise RuntimeError("ADMIN_TELEGRAM_ID не настроен")
        # Формируем информацию о пользователе
        user_info = (
            bot_text('📨 <b>Новое сообщение от пользователя!</b>\n👤 Имя: {{0}}\n🔗 Username: @{{1}}', f'{message.from_user.full_name}', f"{(message.from_user.username if message.from_user.username else 'Нет')}")
        )

        # 1. Сначала отправляем админу "карточку" пользователя
        await bot.send_message(chat_id=admin_id, text=user_info, parse_mode="HTML")

        # 2. Затем используем send_copy (копируем сообщение пользователя админу)
        # send_copy работает и для фото, и для видео, и для текста, сохраняя подписи
        await message.send_copy(chat_id=admin_id)

        # Подтверждение пользователю
        await message.answer(bot_text("✅ <b>Ваше сообщение отправлено администратору!</b>\nСпасибо за обратную связь."))

    except Exception as e:
        logger.error(f"Failed to send feedback: {e}")
        await message.answer(bot_text("❌ Произошла ошибка при отправке. Попробуйте позже."))

    finally:
        # Выходим из состояния ожидания
        await state.clear()
