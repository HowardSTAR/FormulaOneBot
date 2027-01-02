"""Small chat cards for a weekend or a three-round calendar preview."""
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.reminder_status import parse_utc, session_phase
from app.services.session_alerts import SESSION_LABELS, next_alert, upcoming_sessions
from app.utils.localized_text import BOT_LANGUAGE, bot_text
from app.utils.time_tools import format_race_time


def _label(ru, en):
    return en if BOT_LANGUAGE.get() == "en" else ru


def _time(event, tz):
    if event.get("race_start_utc"):
        return escape(format_race_time(event["race_start_utc"], tz))
    return escape(str(event.get("date") or bot_text("Время уточняется")))


def event_tags(event, now, *, show_phase=False):
    phase, _ = session_phase(event, "race", now)
    tags = []
    if phase == "cancelled":
        tags.append(_label("Отмена", "Cancelled"))
    elif phase == "postponed":
        tags.append(_label("Перенос", "Postponed"))
    elif show_phase:
        finished = phase == "finished" or (phase == "unknown" and event.get("date")
                                           and str(event["date"]) < now.date().isoformat())
        if finished:
            tags.append(_label("Итоги", "Completed"))
        elif phase == "live":
            tags.append(_label("По расписанию идёт", "Scheduled now"))
        elif phase == "before":
            tags.append(_label("Впереди", "Upcoming"))
    if event.get("is_sprint_weekend") or event.get("sprint_start_utc") or event.get("sprint_quali_start_utc"):
        tags.append(_label("Спринт", "Sprint"))
    return " · ".join(tags)


def _button(text, data, primary=False):
    return InlineKeyboardButton(text=text, callback_data=data, style="primary" if primary else None)


def weekend_summary(season, event, settings, now):
    """None means a group. Never show a member's reminders in a group."""
    tz = (settings or {}).get("timezone") or "Europe/Moscow"
    round_num = event["round"]
    key = f"{season}_{round_num}"
    phase, estimated = session_phase(event, "race", now)
    done = phase == "finished"
    title = escape(str(event.get("event_name") or bot_text("Гран-при")))
    lines = [f"🏁 <b>{season} · {round_num:02d} · {title}</b>"]
    schedule = _button(_label("Расписание", "Schedule"), f"weekend_{key}", not done)
    top = [schedule]
    other = []
    if phase in ("cancelled", "postponed"):
        lines.append(event_tags(event, now))
        top = []
    else:
        label = _label("Гонка", "Race")
        lines.append(f"{label} · {_time(event, tz)}")
        if done:
            top.insert(0, _button(_label("Результаты", "Results"), f"race_{key}", True))
        else:
            if phase == "live":
                lines.append(_label("По расписанию гонка идёт", "Scheduled now") if estimated else "LIVE")
            upcoming = min(upcoming_sessions([event], now), key=lambda item: item[2], default=None)
            if upcoming and upcoming[1] != "race":
                _, kind, start = upcoming
                session = SESSION_LABELS[kind][int(BOT_LANGUAGE.get() == "en")]
                lines.append(f"{session} · {escape(format_race_time(start.isoformat(), tz))}")
            if settings is not None and phase in ("before", "unknown"):
                due = next_alert([event], settings.get("reminder_sessions", 0), settings.get("notify_before_minutes", []), now)
                action = _label("Напомнить", "Remind me")
                if due:
                    when, _, kind, _ = due
                    session = SESSION_LABELS[kind][int(BOT_LANGUAGE.get() == "en")]
                    reminder = _label("Напоминание", "Reminder")
                    lines.append(f"⏰ {reminder} · {session} · {escape(format_race_time(when.isoformat(), tz))}")
                    action = _label("Изменить", "Edit")
                top.append(_button(action, f"reminders:{key}"))
            if any(session_phase(event, kind, now)[0] == "live" for kind in SESSION_LABELS):
                other.append(_button(_label("Лайв-тайминг", "Live timing"), "timing_open"))
        if done or session_phase(event, "quali", now)[0] in ("live", "finished"):
            other.insert(0, _button(_label("Квалификация", "Qualifying"), f"quali_{key}"))
    last = [_button(bot_text("❌ Закрыть"), "close_menu")]
    if settings is not None:
        last.insert(0, _button(bot_text("⚙️ Настройки"), f"settings_race_{season}"))
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=[row for row in (top, other, last) if row])


def calendar_preview(season, events, tz, now):
    races = [r for r in events if not r.get("is_testing") and r.get("round")]
    def day(race):
        start = parse_utc(race.get("race_start_utc"))
        return start.date().isoformat() if start else str(race.get("date") or "")
    races.sort(key=lambda r: (day(r), r["round"]))
    upcoming = [r for r in races if day(r) >= now.date().isoformat() and session_phase(r, "race", now)[0] != "finished"]
    selected = upcoming[:3] if upcoming else races[-3:]
    heading = _label("Ближайшие этапы", "Upcoming rounds") if upcoming else _label("Последние этапы", "Latest rounds")
    lines = [f"📅 <b>{heading} · {season}</b>"]
    for event in selected:
        tags = event_tags(event, now)
        title = escape(str(event.get("event_name") or bot_text("Гран-при")))
        lines.append(f"<b>{event['round']:02d} · {title}</b>\n{_time(event, tz)}" + (f" · {tags}" if tags else ""))
    if not selected:
        lines.append(bot_text("Нет расписания"))
    more = _button(_label("Весь сезон", "Full season"), f"season_image:{season}", True)
    close = _button(bot_text("❌ Закрыть"), "close_menu")
    rows = [[more, close]]
    if not upcoming:
        results = next((r for r in reversed(selected) if session_phase(r, "race", now)[0] == "finished"), None)
        if results:
            index = results["round"]
            rows.insert(0, [_button(_label(f"Результаты этапа {index}", f"Round {index} results"), f"race_{season}_{index}")])
    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)
