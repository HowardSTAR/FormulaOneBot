from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.utils.localized_text import BOT_LANGUAGE, bot_text

RU_MONTHS = {
    1: 'января', 2: 'февраля', 3: 'марта', 4: 'апреля', 5: 'мая', 6: 'июня',
    7: 'июля', 8: 'августа', 9: 'сентября', 10: 'октября', 11: 'ноября', 12: 'декабря'
}


def telegram_time(value, user_timezone="Europe/Moscow", *, relative=False, fallback=None):
    """Native date entity with a useful absolute fallback for older clients."""
    if isinstance(value, datetime):
        value = value.isoformat()
    if not value:
        return bot_text("Время уточняется")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        stamp = int(parsed.timestamp())
    except (ValueError, TypeError, AttributeError):
        return escape(str(value))
    fallback = escape(fallback if fallback is not None else format_race_time(value, user_timezone))
    return f'<tg-time unix="{stamp}" format="{"r" if relative else "wDt"}">{fallback}</tg-time>'

def format_race_time(utc_time_str: str, user_timezone_str: str = "Europe/Moscow") -> str:
    """
    Принимает UTC строку.
    Возвращает: "08 марта 18:00 (UTC+3)" (без запятой)
    """
    if not utc_time_str:
        return bot_text("Время не определено")

    try:
        utc_dt = datetime.fromisoformat(utc_time_str.replace("Z", "+00:00"))
        if utc_dt.tzinfo is None:
            utc_dt = utc_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return utc_time_str

    try:
        user_tz = ZoneInfo(user_timezone_str)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        user_tz = ZoneInfo("Europe/Moscow")

    local_dt = utc_dt.astimezone(user_tz)

    day = local_dt.day
    month_name = local_dt.strftime("%b") if BOT_LANGUAGE.get() == "en" else RU_MONTHS.get(local_dt.month, "")
    time_str = local_dt.strftime("%H:%M")

    minutes = int(local_dt.utcoffset().total_seconds() // 60)
    hours, remainder = divmod(abs(minutes), 60)
    offset = f"{'+' if minutes > 0 else '-'}{hours}" if minutes else ""
    if remainder:
        offset += f":{remainder:02d}"
    return f"{day} {month_name} {time_str} (UTC{offset})"
