"""Shared planning rules for session reminders and forecast deadlines."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.services.reminder_status import parse_utc, session_phase
from app.session_reminders import SESSION_BITS, reminder_enabled, session_enabled

SESSION_LABELS = {
    "practice1": ("Практика 1", "Practice 1"), "practice2": ("Практика 2", "Practice 2"),
    "practice3": ("Практика 3", "Practice 3"), "quali": ("Квалификация", "Qualifying"),
    "sprint_quali": ("Спринт-квалификация", "Sprint qualifying"), "sprint": ("Спринт", "Sprint"),
    "race": ("Гонка", "Race"),
}
QUIET_START_HOUR = 21
QUIET_END_HOUR = 10


def quiet_at(instant, name):
    try:
        zone = ZoneInfo(name)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo("Europe/Moscow")
    hour = instant.astimezone(zone).hour
    return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR


def upcoming_sessions(schedule, now):
    for event in schedule:
        if not event.get("round") or event.get("is_testing"):
            continue
        for kind in SESSION_BITS:
            start = parse_utc(event.get(f"{kind}_start_utc"))
            if start and start > now and session_phase(event, kind, now)[0] == "before":
                yield event, kind, start


def next_alert(schedule, sessions, intervals, now):
    candidates = (
        (due, start, kind, event)
        for event, kind, start in upcoming_sessions(schedule, now)
        if session_enabled(sessions, kind)
        for minutes in intervals
        if (due := start - timedelta(minutes=minutes)) >= now
    )
    return min(candidates, key=lambda item: item[:3], default=None)


async def upcoming_for_settings():
    from app.f1_data import get_season_schedule_short_async

    now = datetime.now(timezone.utc)
    schedule = await get_season_schedule_short_async(now.year) or []
    if now.month == 12 and not any(upcoming_sessions(schedule, now)):
        # A season finale is still on track after the last scheduled start.
        if not any(session_phase(event, kind, now)[0] == "live" for event in schedule for kind in SESSION_LABELS):
            schedule = await get_season_schedule_short_async(now.year + 1) or schedule
    return now, schedule


def forecast_kind(event, start, kind, minutes):
    if kind not in {"quali", "sprint_quali"}:
        return False
    from app.services.prediction_service import PREDICTION_CLOSING_LEAD, get_prediction_window, sprint_prediction_deadline

    opens, deadline = get_prediction_window(event)
    if kind == "sprint_quali":
        deadline = sprint_prediction_deadline(event)
    return bool(opens and deadline == start and opens <= start - PREDICTION_CLOSING_LEAD
                and timedelta(minutes=minutes) == PREDICTION_CLOSING_LEAD)


def subscribed_to_deadline(user, season, round_num, kind, lead):
    return bool(kind and session_enabled(user["reminder_sessions"], kind) and reminder_enabled(
        user["notify_before_mask"], user["notify_before"], f"reminder:{season}:{round_num}:{kind}:{lead}",
    ))


def closing_key(season, round_num, kind):
    return f"prediction-closing:{season}:{round_num}" + (":sprint" if kind == "sprint_quali" else "")


def forecast_note(language, kind=None):
    if kind == "sprint_quali":
        return ("Sprint predictions close at the start." if language == "en"
                else "Приём прогнозов на спринт закроется со стартом.")
    return ("Predictions close at the start." if language == "en" else "Приём прогнозов закроется со стартом.")


def without_forecast_note(body):
    for language in ("ru", "en"):
        for kind in ("quali", "sprint_quali"):
            suffix = "\n\n" + forecast_note(language, kind)
            if body.endswith(suffix):
                return body[:-len(suffix)]
    return body


async def telegram_deadline_guard(conn, row, user, now):
    """Prefer an actual combined receipt; give the reminder worker a short head start."""
    key = row["event_key"]
    if not key.startswith("prediction:closing:"):
        return None
    from app.services.prediction_service import PREDICTION_CLOSING_LEAD
    from app.services.schedule_changes import closing_current, closing_session, reminder_key

    _, _, season, round_num, *suffix = key.split(":")
    session = await closing_session(conn, season, round_num, suffix)
    minutes = int(PREDICTION_CLOSING_LEAD.total_seconds() / 60)
    if not closing_current(session, suffix, row["expires"]):
        return "cancelled", "schedule_changed", None, 0
    if not session or session["kind"] == "race" or not subscribed_to_deadline(user, season, round_num, session["kind"], minutes):
        return None
    combined_key = reminder_key(season, round_num, session["kind"], minutes, session) + f":{row['telegram_id']}"
    found = await (await conn.execute(
        """SELECT 1 FROM telegram_deliveries d JOIN delivery_payloads p USING(event_key)
           WHERE d.event_key=? AND d.telegram_id=? AND d.status NOT IN ('cancelled','failed','expired','blocked')
           AND json_extract(p.payload,'$.actions[0].kwargs._forecast_deadline') IS NOT NULL""",
        (combined_key, row["telegram_id"]),
    )).fetchone()
    if found:
        return "cancelled", "merged_with_session", None, 0
    wait_until = row["expires"] - PREDICTION_CLOSING_LEAD.total_seconds() + 100
    if now < wait_until:
        return "retry", "waiting_for_session_reminder", None, wait_until
    return None


async def session_timeline():
    from app.f1_data import get_testing_schedule_async
    from app.services.reminder_status import STATUS_KEYS, parse_utc, session_phase
    from app.session_duration import SESSION_MINUTES

    now, schedule = await upcoming_for_settings()
    events = list(schedule)
    for year in {now.year, *(int(e["season"]) for e in events if e.get("season"))}:
        events.extend(await get_testing_schedule_async(year))
    sessions = {}
    for event in events:
        if not event.get("round"):
            continue
        testing = bool(event.get("is_testing"))
        for kind in (("race",) if testing else SESSION_LABELS):
            phase, _ = session_phase(event, kind, now)
            if phase not in {"before", "live"}:
                continue
            start = parse_utc(event.get(f"{kind}_start_utc"))
            if start is None:
                continue
            end = parse_utc(event.get(f"{kind}_end_utc"))
            if not end or end <= start:
                end = start + timedelta(minutes=SESSION_MINUTES[kind])
            if end <= now:
                end = now + timedelta(minutes=15)  # Explicitly still in progress.
            season = int(event.get("season") or start.year)
            number = int(event["round"])
            status = str(event.get(STATUS_KEYS.get(kind, f"{kind}_status")) or "").lower().strip()
            sessions[season, number, kind] = {
                "season": season, "round": number,
                "event": "Предсезонные тесты" if testing else event.get("event_name") or f"Этап {number}",
                "kind": kind, "label": f"Тесты · День {abs(number)}" if testing else SESSION_LABELS[kind][0],
                "start": int(start.timestamp()), "end": int(end.timestamp()),
                "confirmed_live": phase == "live" and status in {"live", "running", "in_progress"},
            }
    return {"sessions": sorted(sessions.values(), key=lambda s: s["start"]), "available": bool(events)}
