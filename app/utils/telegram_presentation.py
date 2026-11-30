"""Bot API 10.3 presentation, with an explicit, privacy-preserving text fallback."""
import os
from app.utils.localized_text import BOT_LANGUAGE, bot_text
from app.services.recap_highlight_text import telegram_highlight_title
from html import escape

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    DisabledButton, InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage,
    InputRichBlockSectionHeading, InputRichBlockParagraph, InputRichBlockDetails,
    InputRichBlockTable, RichBlockTableCell,
    InputRichBlockPhoto, InputMediaPhoto, RichTextSpoiler,
)


def rich_enabled():
    return os.getenv("TELEGRAM_RICH_MESSAGES", "1").lower() not in {"0", "false", "off"}


def disabled_button(label: str):
    return InlineKeyboardButton(text=label, disabled=DisabledButton())


def personal_buttons(season: int, round_num: int, keyboard=None):
    rows = list(keyboard.inline_keyboard) if keyboard else []
    rows.append([
        InlineKeyboardButton(text=bot_text("Мой разбор"), callback_data=f"personal:review:{season}:{round_num}", style="primary"),
        InlineKeyboardButton(text=bot_text("Мои лиги"), callback_data=f"personal:leagues:{season}:{round_num}"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def table(headers, rows):
    return InputRichBlockTable(is_compact=True, is_striped=True, cells=[
        [RichBlockTableCell(text=str(value), align="left", valign="top", is_header=header)
         for value in row]
        for header, row in [(True, headers), *[(False, row) for row in rows]]
    ])


def race_card(event_name, season, round_num, rows, recap=None, *, photo=None, favorites=""):
    """Rows are the already verified classification, not live positions."""
    ordered = sorted(rows, key=lambda row: int(row["pos"]) if str(row.get("pos", "")).isdigit() else 999)
    cells = [[row.get("pos", "—"), row.get("driver", "—"), row.get("points", "—")] for row in ordered]
    blocks = [InputRichBlockSectionHeading(text=bot_text('{{0}} · {{1}}, этап {{2}}', str(event_name), str(season), str(round_num)), size=3)]
    if cells and photo is not None:
        blocks.append(InputRichBlockPhoto(photo=InputMediaPhoto(
            media=photo, parse_mode=None, show_caption_above_media=False,
        )))
    elif cells:
        blocks.append(table([bot_text("Место"), bot_text("Пилот"), bot_text("Очки")], cells[:5]))
        blocks.append(InputRichBlockDetails(summary=bot_text("Полная классификация"), blocks=[table([bot_text("Место"), bot_text("Пилот"), bot_text("Очки")], cells)]))
    else:
        blocks.append(InputRichBlockParagraph(text=(recap or {}).get("note") or bot_text("Ждём подтверждённую классификацию.")))
    if favorites:
        blocks.append(InputRichBlockParagraph(text=RichTextSpoiler(text=favorites)))
    if recap is None:
        return InputRichMessage(blocks=blocks)
    for item in recap.get("items", [])[:3]:
        blocks.extend([InputRichBlockSectionHeading(text=item["title"], size=5), InputRichBlockParagraph(text=item["text"])])
    if recap.get("chronicle"):
        blocks.append(InputRichBlockSectionHeading(text=bot_text("Интересные моменты гонки"), size=4))
        for item in recap["chronicle"][:4]:
            blocks.append(InputRichBlockParagraph(text=telegram_highlight_title(item)))
    blocks.append(InputRichBlockParagraph(text=bot_text("Изменения чемпионата — за весь уик-энд.") + (
        bot_text(" Часть данных ещё не подтверждена.") if recap.get("status") == "partial" else "")))
    return InputRichMessage(blocks=blocks)


def race_fallback(event_name, season, round_num, rows, recap=None, *, favorites=""):
    from app.services.race_recap import format_recap_telegram
    classification = "\n".join(escape(bot_text('{{0}}. {{1}} · {{2}} очк.', str(row.get('pos', '—')), str(row.get('driver', '—')), str(row.get('points', '—')))) for row in rows)
    details = (format_recap_telegram(recap) or escape(recap.get("note", ""))) if recap is not None else ""
    return (bot_text('🏁 <b>{{0}}</b> · {{1}}, этап {{2}}\n\n', str(escape(event_name)), str(season), str(round_num))
            + (f'<tg-spoiler>{escape(favorites)}</tg-spoiler>\n\n' if favorites else '')
            + details + "\n\n" + classification
            + (bot_text('\n\nИзменения чемпионата — за весь уик-энд.') if recap is not None else "")).rstrip()


def review_card(review):
    points = bot_text("Расчёт ещё не завершён") if review["points"] is None else bot_text("Ваш результат: {{0}}/{{1}}", str(review["points"]), str(review["max_points"]))
    title = review["event_name"]
    if title == f"Этап {review.get('round')}":
        title = bot_text("Этап {{0}}", str(review['round']))
    blocks = [InputRichBlockSectionHeading(text=title, size=3), InputRichBlockParagraph(text=points)]
    rows, explanations = [], []
    for item in review["items"]:
        def value(v):
            if v is None:
                return bot_text("Нет данных")
            if item["key"] == "safety_car":
                return bot_text("Да") if v else bot_text("Нет")
            return ", ".join(map(str, v)) if isinstance(v, list) else str(v)
        award = bot_text("Ожидаем данные") if item["status"] == "unavailable" else bot_text("Нет разбивки") if item["points"] is None else f"{item['points']}/{item['maximum']}"
        label = bot_text(item["label"])
        rows.append([label, value(item["predicted"]), value(item["actual"]), award])
        explanations.append(InputRichBlockParagraph(text=f"{label}: {_review_reason(item)}"))
    blocks.append(table([bot_text("Пункт"), bot_text("Ваш выбор"), bot_text("Результат"), bot_text("Баллы")], rows))
    blocks.append(InputRichBlockDetails(summary=bot_text("Как начислены баллы"), blocks=explanations))
    fallback = f"<b>{escape(title)}</b>\n{escape(points)}\n\n" + "\n\n".join(
        escape(" · ".join(map(str, row))) for row in rows)
    return InputRichMessage(blocks=blocks), fallback


def _review_reason(item):
    reason = item["reason"]
    if BOT_LANGUAGE.get() != "en":
        return reason
    status = item["status"]
    if status == "exact":
        if item["key"] == "first_retirement_driver":
            return f"One of the drivers in the first retirement group: +{item['points']}."
        return f"Exact match: +{item['points']}."
    if status == "partial":
        position = item.get("position")
        finish = f"Your driver finished P{position}. " if position is not None else ""
        return f"{finish}Partial match: +{item['points']}."
    return {
        "miss": "No points awarded.",
        "unknown": "The saved results do not provide a breakdown for this pick.",
        "unavailable": "This result is pending. It does not count towards the maximum score yet.",
    }.get(status, "A scoring breakdown is unavailable.")


def leagues_card(view, user_id):
    title = bot_text('Мои лиги · {{0}}', str(view['total']))
    blocks = [InputRichBlockSectionHeading(text=title, size=3)]
    fallback = [f"<b>{escape(title)}</b>"]
    for league in view['leagues']:
        name = league['name'][:100]
        scope = bot_text('Мини-чемпионат · 3 этапа') if league['mode'] == 'cup' else bot_text('Сезон')
        context = bot_text('{{0}} {{1}} · Участников: {{2}}', str(scope), str(league['season']), str(league['participants']))
        blocks.extend([InputRichBlockSectionHeading(text=name, size=4),
                       InputRichBlockParagraph(text=context)])
        lines = [f"<b>{escape(name)}</b>", escape(context)]
        entries = list(league['top'])
        own = league['own']
        if own and all(entry['user_id'] != user_id for entry in entries):
            entries.append(own)
        if entries:
            rows = [[entry['place'], entry['display_name'] + (bot_text(' (вы)') if entry['user_id'] == user_id else ''),
                     entry['total_points']] for entry in entries]
            blocks.append(table([bot_text('Место'), bot_text('Участник'), bot_text('Баллы')], rows))
            lines.extend(escape(bot_text('#{{0}} · {{1}} — {{2}} баллов', str(place), str(name), str(points))) for place, name, points in rows)
        else:
            blocks.append(InputRichBlockParagraph(text=bot_text('Результатов пока нет.')))
            lines.append(bot_text('Результатов пока нет.'))
        own_text = (bot_text('Ваше место: #{{0}} · {{1}} баллов', str(own['place']), str(own['total_points'])) if own
                    else bot_text('Вашего результата пока нет. Сделайте первый прогноз.'))
        blocks.append(InputRichBlockParagraph(text=own_text))
        lines.append(escape(own_text))
        fallback.append('\n'.join(lines))
    if not view['total']:
        text = bot_text('Вы пока не состоите в лигах.')
        blocks.append(InputRichBlockParagraph(text=text))
        fallback.append(text)
    if view['pages'] > 1:
        text = bot_text('Страница {{0}} из {{1}}', str(view['page'] + 1), str(view['pages']))
        blocks.append(InputRichBlockParagraph(text=text))
        fallback.append(text)
    return InputRichMessage(blocks=blocks), '\n\n'.join(fallback)


def feature_rejected(exc):
    description = str(exc).lower()
    return any(part in description for part in ("method not found", "unsupported", "not supported", "rich_message", "rich message"))


async def send_card(bot, chat_id, card, fallback_text, **kwargs):
    """Never retry an ambiguous send, and never drop an ephemeral receiver."""
    if rich_enabled():
        try:
            return await bot.send_rich_message(chat_id=chat_id, rich_message=card, **kwargs)
        except TelegramBadRequest as exc:
            if not feature_rejected(exc):
                raise
    photo = next((block.photo for block in card.blocks if block.type == 'photo'), None)
    if photo is not None:
        if len(fallback_text) <= 1000:
            return await bot.send_photo(chat_id=chat_id, photo=photo.media, caption=fallback_text, parse_mode='HTML', **kwargs)
        heading = next((block.text for block in card.blocks if block.type == 'heading'), bot_text('Итоги гонки'))
        await bot.send_photo(chat_id=chat_id, photo=photo.media, caption=heading, **kwargs)
    return await bot.send_message(chat_id=chat_id, text=fallback_text, parse_mode="HTML", **kwargs)


def fallback_actions(card, text, options):
    """Ordinary transport actions; the outbox persists progress between sends."""
    photo = next((block.photo for block in card.blocks if block.type == 'photo'), None)
    if photo is None:
        return [{'method': 'send_message', 'kwargs': dict(text=text, parse_mode='HTML', **options)}]
    if len(text) <= 1000:
        return [{'method': 'send_photo', 'kwargs': dict(photo=photo.media, caption=text, parse_mode='HTML', **options)}]
    heading = next((block.text for block in card.blocks if block.type == 'heading'), bot_text('Итоги гонки'))
    return [{'method': 'send_photo', 'kwargs': dict(photo=photo.media, caption=heading, **options)},
            {'method': 'send_message', 'kwargs': dict(text=text, parse_mode='HTML', **options)}]
