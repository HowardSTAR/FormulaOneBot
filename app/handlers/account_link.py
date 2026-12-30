"""Telegram handlers for website account linking."""

from __future__ import annotations

from app.utils.localized_text import bot_text
from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.filters.command import CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.db import db, get_or_create_user
from app.services.account_link_service import AccountLinkService, LinkConflict, LinkError

router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")


def _service() -> AccountLinkService:
    return AccountLinkService(db)


def _confirmation_keyboard(hint: str, conflict: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if conflict:
        rows.extend(
            [
                [InlineKeyboardButton(text=bot_text("Сохранить профиль сайта"), callback_data=f"link:web:{hint}")],
                [InlineKeyboardButton(text=bot_text("Сохранить профиль Telegram"), callback_data=f"link:telegram:{hint}")],
            ]
        )
    else:
        rows.append([InlineKeyboardButton(text=bot_text("Подтвердить привязку"), callback_data=f"link:web:{hint}", style="success")])
    rows.append([InlineKeyboardButton(text=bot_text("Отмена"), callback_data=f"link:cancel:{hint}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(CommandStart(deep_link=True, magic=F.args.startswith("link_")))
async def start_account_link(message: Message, command: CommandObject) -> None:
    args = command.args or ""
    if not args.startswith("link_") or not message.from_user:
        return
    token = args.removeprefix("link_")
    try:
        await get_or_create_user(message.from_user.id)
        details = await _service().inspect_web_link(token, message.from_user.id)
    except LinkError as exc:
        await message.answer(bot_text('Ссылка привязки недействительна: {{0}}', bot_text(str(exc))))
        return
    web_email = details["web_user"].get("email") or bot_text('аккаунт сайта')
    conflict_note = (
        bot_text('\n\nУ вас уже есть отдельный Telegram-профиль с данными. Выберите, какой профиль считать основным. Избранное, голоса и настройки второго профиля будут перенесены.')
        if details["conflict"] else ""
    )
    await message.answer(
        bot_text('Привязать Telegram к {{0}}?{{1}}', f'{web_email}', f'{conflict_note}'),
        reply_markup=_confirmation_keyboard(token[-16:], details["conflict"]),
    )


@router.message(Command("link"))
async def create_or_consume_link_code(message: Message, command: CommandObject) -> None:
    if not message.from_user:
        return
    try:
        await get_or_create_user(message.from_user.id)
        generated = await _service().create_bot_code(message.from_user.id)
        await message.answer(
            bot_text('Введите этот код в форме привязки на сайте:\n\n<code>{{0}}</code>\n\nКод действует 5 минут.', f"{generated['code']}")
        )
    except LinkConflict:
        await message.answer(
            bot_text("Оба аккаунта содержат данные. Используйте ссылку с сайта, чтобы выбрать основной профиль.")
        )
    except LinkError as exc:
        await message.answer(bot_text('Не удалось выполнить привязку: {{0}}', bot_text(str(exc))))


@router.callback_query(F.data.regexp(r"^link:(web|telegram|cancel):[A-Za-z0-9_-]{16}$"))
async def account_link_callback(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.data:
        return
    if not callback.message:
        await callback.answer(bot_text("Сообщение больше недоступно"), show_alert=True)
        return
    _, action, hint = callback.data.split(":", 2)
    try:
        if action == "cancel":
            await _service().cancel_by_hint(hint, callback.from_user.id)
            await callback.message.edit_text(bot_text("Привязка отменена."))
        else:
            strategy = "keep_web" if action == "web" else "keep_telegram"
            result = await _service().approve_by_hint(hint, callback.from_user.id, strategy)
            await callback.message.edit_text(
                bot_text('Аккаунты успешно связаны. Основной профиль: #{{0}}.', f"{result['user']['id']}")
            )
        await callback.answer()
    except LinkError as exc:
        await callback.answer(bot_text(str(exc)), show_alert=True)
