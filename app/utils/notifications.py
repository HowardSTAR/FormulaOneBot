import html
import json
import re
import asyncio
from app.utils.localized_text import bot_locale, bot_text
import logging
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot
from aiogram.types import BufferedInputFile
from app.utils.mini_app_links import mini_app_button, destination_buttons
from app.services.race_recap import get_race_recap_with_news as get_race_recap, recap_caption
from app.services.race_highlights import personalize_recap
from app.services.race_report import favorites_text
from app.utils.telegram_presentation import race_card, race_fallback, personal_buttons, rich_enabled
from app.services.delivery_adapters import encode, queue_actions, queued_rich_message
from app.utils.time_tools import telegram_time
from app.services.classification import qualifying_order_confirmed, publishable_results
from app.services.web_notifications import classification as web_classification, publish_safely as publish_web, has_members as has_web_members

from app.db import (
    db,
    get_users_favorites_for_notifications,
    get_last_notified_round,
    set_last_notified_round,
    get_last_notified_recap_round,
    set_last_notified_recap_round,
    get_last_notified_quali_round,
    set_last_notified_quali_round,
    get_last_notified_sprint_quali_round,
    set_last_notified_sprint_quali_round,
    get_last_notified_sprint_round,
    set_last_notified_sprint_round,
    get_last_notified_voting_invite_round,
    set_last_notified_voting_invite_round,
    get_last_notified_voting_round,
    set_last_notified_voting_round,
    get_race_avg_for_round,
    get_driver_vote_winner,
    get_all_group_chats,
    was_reminder_sent,
    set_reminder_sent,
)
import pandas as pd

from app.f1_data import (
    get_season_schedule_short_async,
    get_testing_schedule_async,
    get_race_results_async,
    get_driver_standings_async,
    get_constructor_standings_async,
    get_quali_for_round_async,
    get_sprint_quali_results_async,
    get_sprint_results_async,
    get_testing_results_async,
    get_driver_full_name_async,
    set_cached_quali_results,
    valid_classification_identity,
)
from app.session_reminders import SESSION_BITS, session_enabled, reminder_intervals
from app.services.delivery_adapters import queued_message as safe_send_message, queued_photo as safe_send_photo, queued_illustrated_message
from app.utils.image_render import create_f1_style_classification_image

logger = logging.getLogger(__name__)

# --- ХЕЛПЕРЫ ОБЩИЕ ---

# Тихий режим: 21:00–10:00 по времени пользователя (без звука)

# Для групп: напоминать за 60 минут, таймзона UTC
GROUP_NOTIFY_BEFORE = 60
GROUP_TIMEZONE = "UTC"


def is_quiet_hours(tz_name: str) -> bool:
    """
    Возвращает True, если сейчас 21:00–10:00 в таймзоне пользователя.
    В этот период уведомления отправляются с disable_notification=True (тихий режим).
    """
    from app.services.session_alerts import quiet_at
    return quiet_at(datetime.now(timezone.utc), tz_name)



def format_time_left(minutes_left: float, language: str = "ru", *, exact: bool = False) -> str:
    if exact and minutes_left >= 1:
        # A poll a few seconds after the deadline should still show the full minute.
        minutes_left = round(minutes_left)
    if not exact and minutes_left >= 20 * 60:
        return "Tomorrow" if language == "en" else "Уже завтра"
    if language == "en":
        if minutes_left <= 0:
            return "Already underway"
        hours, minutes = divmod(int(minutes_left), 60)
        parts = [value for value in (f"{hours} h" if hours else "", f"{minutes} min" if minutes else "") if value]
        return f"In {' '.join(parts)}" if parts else "In less than a minute"
    if minutes_left <= 0: return "УЖЕ ИДЁТ"
    hours = minutes_left // 60
    minutes = int(minutes_left % 60)
    parts = []
    if hours > 0: parts.append(f"{int(hours)} ч.")
    if minutes > 0: parts.append(f"{minutes} мин.")
    return f"Через {' '.join(parts)}" if parts else "Менее чем через минуту"



def _event_reminder_key(event_kind: str, notify_before: int) -> tuple[bool, int]:
    """
    Возвращает (is_quali, notify_key) для дедупликации.
    В БД есть только is_quali + notify_before_min, поэтому для спринт-событий используем смещение.
    """
    base = int(notify_before)
    if event_kind in ("practice1", "practice2", "practice3"):
        return False, base + 2000 * (int(event_kind[-1]) + 1)
    if event_kind == "quali":
        return True, base
    if event_kind == "sprint":
        return False, base + 2000
    if event_kind == "sprint_quali":
        return True, base + 2000
    return False, base


def get_notification_text(
    race: dict,
    user_tz_name: str,
    minutes_left: float,
    for_quali: bool = False,
    event_kind: str | None = None,
    for_group: bool = False,
    phase: str | None = None,
    estimated: bool = False,
    language: str = "ru",
    details_only: bool = False,
) -> str:
    """Reminder and in-place lifecycle text; groups omit the absolute time line."""
    if event_kind is None:
        event_kind = "quali" if for_quali else "race"
    english = language == "en"
    testing = bool(race.get("is_testing"))
    default_name = "Grand Prix" if english else "Гран-при"
    if testing:
        default_name = "Testing day" if english else "Тестовый день"
    event_name = html.escape(str(race.get('event_name') or default_name))
    if testing and race.get("testing_day"):
        event_name = f"Day {race['testing_day']}" if english else f"День {race['testing_day']}"
    dt_key_map = {
        "race": "race_start_utc",
        "quali": "quali_start_utc",
        "sprint": "sprint_start_utc",
        "sprint_quali": "sprint_quali_start_utc",
        "practice1": "practice1_start_utc",
        "practice2": "practice2_start_utc",
        "practice3": "practice3_start_utc",
    }
    dt_key = dt_key_map.get(event_kind, "race_start_utc")
    dt_str = race.get(dt_key)
    if not dt_str and phase not in {"cancelled", "postponed"}:
        dt_str = race.get("race_start_utc")
    try:
        dt_utc = datetime.fromisoformat(dt_str)
        if dt_utc.tzinfo is None: dt_utc = dt_utc.replace(tzinfo=timezone.utc)
        user_tz = ZoneInfo(user_tz_name)
        local_dt = dt_utc.astimezone(user_tz)
        start_time_str = local_dt.strftime("%H:%M")
        start_date_str = local_dt.strftime("%Y-%m-%d" if english else "%d.%m.%Y")
    except Exception:
        start_time_str = "??:??"
        start_date_str = "TBC" if english else "??.??.????"

    if phase is None:
        from app.services.reminder_status import session_phase, parse_utc
        started = parse_utc(dt_str)
        if started:
            phase, estimated = session_phase(race, event_kind, started-timedelta(minutes=minutes_left))
        else:
            phase = "before" if minutes_left > 0 else "unknown"
    titles = {
        "race": ("🏎", "Гонка", "Скоро гонка"),
        "quali": ("⏱", "Квалификация", "Скоро квалификация"),
        "sprint_quali": ("⏱", "Спринт-квалификация", "Скоро спринт-квалификация"),
        "sprint": ("⚡", "Спринт", "Скоро спринт"),
        **{f"practice{i}": ("🏎", f"Практика {i} (FP{i})", f"Скоро практика {i} (FP{i})") for i in (1, 2, 3)},
    }
    if english:
        titles = {
            "race": ("🏎", "Race", "Race starting soon"),
            "quali": ("⏱", "Qualifying", "Qualifying starting soon"),
            "sprint_quali": ("⏱", "Sprint Qualifying", "Sprint Qualifying starting soon"),
            "sprint": ("⚡", "Sprint", "Sprint starting soon"),
            **{f"practice{i}": ("🏎", f"Free Practice {i}", f"Free Practice {i} starting soon") for i in (1, 2, 3)},
        }
    emoji, title, upcoming_title = titles.get(event_kind, titles["race"])
    if testing:
        emoji = "🧪"
        title = upcoming_title = "Pre-season testing" if english else "Предсезонные тесты"
    is_race = event_kind == "race" and not testing
    time_suffix = " (UTC)" if user_tz_name == "UTC" else (" (your local time)" if english else " (по вашему времени)")
    local_time = "TBC" if english and not dt_str else telegram_time(dt_str, user_tz_name, fallback=start_time_str + time_suffix)
    if phase == "before":
        heading = f"{emoji} {upcoming_title}!"
        countdown = telegram_time(dt_str, user_tz_name, relative=True,
                                  fallback=format_time_left(minutes_left, language, exact=testing))
        event_line = (f"{event_name} · {countdown}" if english else f"{countdown} старт: {event_name}") + (" 🏁" if is_race else "")
        time_label = "Starts at" if english else "Начало в"
    elif phase == "finished":
        heading = f"{emoji} {title}"
        label = ("Race complete" if is_race else "Session complete") if english else ("Этап прошёл" if is_race else "Сессия прошла")
        event_line = f"🏁 {label}: {event_name}"
        time_label = "Started at" if english else "Начало было в"
    elif phase == "postponed":
        heading = f"{emoji} {title} · " + ("postponed" if english else "перенос")
        detail = "New start time to be confirmed." if english else "Новое время старта уточняется."
        return f"{heading}\n\n{event_name}\n{detail}"
    elif phase == "cancelled":
        heading = f"{emoji} {title} — " + ("canceled" if english else "отмена")
        event_line = f"Session canceled: {event_name}" if english else f"Сессия отменена: {event_name}"
        time_label = "Scheduled start" if english else "Планировалось начало в"
    else:
        heading = f"{emoji} {title}"
        if phase == "live":
            heading += " — LIVE" if english else " — УЖЕ ИДЁТ"
        event_line = event_name
        time_label = "Started at" if english else "Начало было в"
    time_line = "" if for_group else f"⏰ {time_label} {local_time}\n"
    schedule_note = ("Status based on the schedule.\n" if english else "Статус по расписанию.\n") if estimated else ""
    if testing and phase == "before":
        schedule_note = "Provisional time from OpenF1.\n" if english else "Предварительное время по расписанию OpenF1.\n"
    from app.services.championship import notification_text
    title_note = ""
    if phase == "before" and not testing and event_kind in {"race", "sprint"}:
        title_note = notification_text(race.get('championship') or {}, language=language)
    track_label, date_label = ("Circuit", "Date") if english else ("Трасса", "Дата")
    details = (f"📍 {track_label}: {html.escape(str(race.get('location') or ''))}\n"
               f"📅 {date_label}: {start_date_str}\n{time_line}{schedule_note}{title_note}")
    return details if details_only else f"{heading}\n\n{event_line}\n{details}"


async def get_users_with_settings(notifications_only: bool = False):
    """Keep disabled Telegram channels and known blocks out of automated delivery."""
    if not db.conn:
        await db.connect()
    query = (
        "SELECT telegram_id, timezone, notify_before, notifications_enabled, reminder_sessions, "
        "results_spoiler, notify_before_mask, language, race_recap_enabled, notification_topics "
        "FROM users WHERE telegram_id IS NOT NULL AND archived_at IS NULL"
    )
    if notifications_only:
        query += (" AND (notification_channel IS NULL OR notification_channel='telegram')"
                  " AND NOT EXISTS (SELECT 1 FROM telegram_blocks b WHERE b.telegram_id=users.telegram_id)")
    async with db.conn.execute(query) as cursor:
        return [tuple(row) for row in await cursor.fetchall()]


async def _subscribers(event_key):
    # Filter before rendering or serializing photos. The worker checks again at delivery.
    from app.services.companion import topic_for
    topic = topic_for(event_key)
    users = await get_users_with_settings(notifications_only=True)
    return [user for user in users if len(user) < 10 or user[9] & topic]


def recipient_language(user):
    return "en" if len(user) > 7 and user[7] == "en" else "ru"


# --- ЗАДАЧА 1: АНОНСЫ (ГОНКИ И ТЕСТЫ) ---

async def _queue_reminder(bot, chat_id, text, photos, **options):
    if photos:
        return await queued_illustrated_message(bot, chat_id, text, photos=photos, **options)
    return await safe_send_message(bot, chat_id, text, **options)


async def check_and_send_notifications(bot: Bot):
    from app.services.race_schedule import parse_utc_iso
    from app.services.reminder_status import session_phase
    from app.services.schedule_changes import observe, reminder_key
    from app.services.session_alerts import forecast_kind

    now = datetime.now(timezone.utc)
    season = now.year
    schedule = await get_season_schedule_short_async(season) or []
    schedule = schedule + await get_testing_schedule_async(season)
    upcoming_events = []
    for event in schedule:
        if event.get("is_cancelled"):
            continue
        for kind in SESSION_BITS:
            if event.get("is_testing") and kind != "race":
                continue
            start = parse_utc_iso(event.get(f"{kind}_start_utc"))
            if start is None or session_phase(event, kind, now)[0] != "before":
                continue
            minutes_left = (start - now).total_seconds() / 60
            if 0 < minutes_left <= 30 * 60:
                upcoming_events.append((event, kind, start, minutes_left))
    snapshots = await observe(season, schedule, now) if db.conn else {}
    if not upcoming_events:
        return

    users = await get_users_with_settings(notifications_only=True)
    group_chats = list(dict.fromkeys(await get_all_group_chats() or []))
    if not users and not group_chats:
        return

    half_window = 1.0

    # Share a fresh snapshot and its rendered artwork across this tick's audience.
    # The next interval/tick gets new standings, including completed Sprint points.
    prepared = {}
    async def prepare(race, kind, language="ru"):
        from app.services.championship_notifications import prepare_reminder
        key = (id(race), kind, language)
        if key not in prepared:
            with bot_locale(language):
                prepared[key] = await prepare_reminder(race, season, kind, schedule=schedule)
        return prepared[key]

    queued_count = 0
    for user in users:
        try:
            tg_id = user[0]
            tz = user[1] or "Europe/Moscow"
            language = recipient_language(user)
            intervals = reminder_intervals(user[6] if len(user) > 6 else None, user[2])

            for race, event_kind, start, mins in upcoming_events:
                if not session_enabled(user[4] if len(user) > 4 else None, event_kind):
                    continue
                notify_min = next((value for value in intervals if abs(mins - value) <= half_window), None)
                if notify_min is None:
                    continue
                round_num = race.get("round")
                is_quali_key, notify_key = _event_reminder_key(event_kind, notify_min)
                snapshot = snapshots.get((round_num, event_kind))
                if round_num is not None and not (snapshot and snapshot["revision"]):
                    if await was_reminder_sent(tg_id, season, round_num, is_quali_key, notify_key):
                        continue

                race, photos = await prepare(race, event_kind, language)
                text = get_notification_text(race, tz, mins, event_kind=event_kind, language=language)
                if race.get("is_testing"):
                    text += "Follow the results in F1Hub." if language == "en" else "Не забудьте следить за результатами!"

                quiet = is_quiet_hours(tz)
                extra = {"reply_markup": await mini_app_button(
                    bot, "Weekend schedule" if language == "en" else "Расписание уик-энда",
                    "/race-details", season=season, round=round_num,
                )} if round_num and not race.get("is_testing") else {}
                if round_num and forecast_kind(race, start, event_kind, notify_min):
                    extra["_forecast_deadline"] = [season, round_num]
                if race.get('championship', {}).get('drivers') or race.get('championship', {}).get('constructors'):
                    extra['reply_markup'] = await mini_app_button(bot, '🏆 Title scenarios' if language == 'en' else '🏆 Все условия титула', '/predictions', tab='form', championship=1)
                if await _queue_reminder(bot, tg_id, text, photos, parse_mode="HTML", disable_notification=quiet, delivery_key=reminder_key(season, round_num, event_kind, notify_min, snapshot), expires=start.timestamp(), **extra):
                    queued_count += 1
                    if round_num is not None:
                        await set_reminder_sent(tg_id, season, round_num, is_quali_key, notify_key)
                await asyncio.sleep(0.05)
        except Exception:
            logger.exception('Could not queue event reminder')
            continue

    # === Рассылка в группы (общая информация, без избранного) — один раз на группу ===
    if group_chats:
        for race, event_kind, start, mins in upcoming_events:
            if event_kind.startswith("practice"):
                continue  # Individual preferences do not change group broadcasts.
            if abs(mins - GROUP_NOTIFY_BEFORE) <= half_window:
                round_num_g = race.get("round")
                is_quali_key, notify_key = _event_reminder_key(event_kind, GROUP_NOTIFY_BEFORE)
                snapshot = snapshots.get((round_num_g, event_kind))
                recipients = []
                for chat_id in group_chats:
                    group_key = -abs(int(chat_id)) if round_num_g is not None else None
                    if group_key is not None and not (snapshot and snapshot["revision"]) and await was_reminder_sent(group_key, season, round_num_g, is_quali_key, notify_key):
                        continue
                    recipients.append((chat_id, group_key))
                if not recipients:
                    continue
                race, photos = await prepare(race, event_kind)
                text = get_notification_text(race, GROUP_TIMEZONE, mins, event_kind=event_kind, for_group=True)
                quiet = is_quiet_hours(GROUP_TIMEZONE)
                for chat_id, group_key in recipients:
                    if await _queue_reminder(bot, chat_id, text, photos, parse_mode="HTML", disable_notification=quiet, delivery_key=reminder_key(season, round_num_g, event_kind, GROUP_NOTIFY_BEFORE, snapshot), expires=start.timestamp()):
                        queued_count += 1
                        if group_key is not None:
                            await set_reminder_sent(group_key, season, round_num_g, is_quali_key, notify_key)
                    await asyncio.sleep(0.05)

    if queued_count > 0:
        logger.info("[Queue Summary] event=reminders queued=%s", queued_count)


# --- ЗАДАЧА 2: РЕЗУЛЬТАТЫ (ГОНКИ И ТЕСТЫ) ---

RACE_RESULTS_MIN_ROWS = 10

def build_results_text(race_name: str, favorites_results: list[dict]) -> str:
    """Текст по избранным пилотам (для тестовых команд)."""
    lines = []
    for item in favorites_results:
        pos_str = f"P{item['pos']}"
        if str(item.get('pos')) == '1': pos_str = "🥇 P1"
        elif str(item.get('pos')) == '2': pos_str = "🥈 P2"
        elif str(item.get('pos')) == '3': pos_str = "🥉 P3"
        lines.append(f"{item['code']}: {pos_str} (+{item.get('points', 0)})")
    return f"🏁 Финиш: {race_name}\n\nВаши фавориты:\n" + "\n".join(lines)


def build_favorites_caption(
    event_name: str,
    driver_results: list[dict],
    team_results: list[dict],
    use_spoiler: bool = True,
) -> str:
    """
    Текст по избранным пилотам и командам.
    use_spoiler=True — оборачивает результаты в <tg-spoiler> (HTML).
    """
    parts = []
    if driver_results:
        lines = []
        for item in driver_results:
            pos_str = f"P{item['pos']}"
            if str(item.get('pos')) == '1': pos_str = "🥇 P1"
            elif str(item.get('pos')) == '2': pos_str = "🥈 P2"
            elif str(item.get('pos')) == '3': pos_str = "🥉 P3"
            lines.append(f"{item['code']}: {pos_str} (+{item.get('points', 0)})")
        parts.append("<b>🏎 Пилоты</b>\n" + "\n".join(lines))
    if team_results:
        lines = []
        for t in team_results:
            lines.append(f"• {t.get('team', '?')}: {t.get('text', '')}")
        parts.append("<b>🏁 Команды</b>\n" + "\n".join(lines))
    if not parts:
        return f"🏁 {event_name}\n\n📊 Результаты на картинке."
    inner = "\n\n".join(parts)
    if use_spoiler:
        return f"🏁 {event_name}\n\n<tg-spoiler>{inner}</tg-spoiler>"
    return f"🏁 {event_name}\n\n{inner}"


SESSION_RESULTS_MIN_ROWS = 10
FINISHED_STATUSES = {"completed", "results_ready", "finished"}


def _format_session_value(value) -> str:
    if value is None or pd.isna(value):
        return "—"
    try:
        seconds = pd.to_timedelta(value).total_seconds()
        if seconds > 0:
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            remainder = seconds % 60
            return f"{hours}:{minutes:02d}:{remainder:06.3f}" if hours else f"{minutes}:{remainder:06.3f}"
    except Exception:
        pass
    text = str(value).strip()
    return text if text and text.lower() not in {"nan", "nat"} else "—"


def _clean_result_text(value) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def _latest_finished_session(
    schedule: list[dict],
    datetime_key: str,
    elapsed_minutes: int,
    status_key: str | None = None,
) -> dict | None:
    now = datetime.now(timezone.utc)
    finished = None
    finished_round = -1
    for event in schedule or []:
        if event.get("is_cancelled"):
            continue
        status = str(event.get(status_key) or "").strip().lower() if status_key else ""
        is_finished = False
        if status in FINISHED_STATUSES:
            is_finished = True
        elif status:
            continue
        else:
            raw = event.get(datetime_key)
            if not raw:
                continue
            try:
                started = datetime.fromisoformat(raw)
                if started.tzinfo is None:
                    started = started.replace(tzinfo=timezone.utc)
                is_finished = now >= started + timedelta(minutes=elapsed_minutes)
            except (TypeError, ValueError):
                continue

        if is_finished:
            try:
                round_num = int(event.get("round"))
            except (TypeError, ValueError):
                round_num = finished_round + 1
            if finished is None or round_num > finished_round:
                finished = event
                finished_round = round_num
    return finished


async def _result_delivery_started(event_type: str, season: int, round_num: int, *, require_web=False) -> bool:
    """A restart must resume a partially queued result instead of baselining it away."""
    stage = f"{season}:{round_num}"
    photo = f"classification:{stage}"
    first, second, web_key = {
        "sprint_qualifying_results": (f"{photo}:20010", f"{photo}:20011", f"{stage}:sprint-quali-results"),
        "sprint_results": (f"{photo}:20020", f"{photo}:20021", f"{stage}:sprint-results"),
        "qualifying_results": (f"{photo}:20000", f"{photo}:20001", f"{stage}:quali-results"),
        "race_results": (f"race-photo:{stage}", f"race-favorites:{stage}", f"{stage}:race-results"),
        "voting_results": (f"voting-results:{stage}", None, f"voting-results:{stage}"),
    }[event_type]
    async with db.session(timeout=30) as conn:
        row = await (await conn.execute(
            """SELECT EXISTS(SELECT 1 FROM web_notification_events WHERE event_key=?) AS web,
                      MIN(b.created) AS first_batch
               FROM telegram_deliveries d JOIN telegram_delivery_batches b USING(event_key)
               WHERE d.event_key LIKE ? OR d.event_key LIKE ?""",
            (web_key, first + ":%", second + ":%" if second else None),
        )).fetchone()
        if row["web"]:
            return True
        if row["first_batch"] is None:
            return False
        # A legacy watermark could advance on Telegram alone during a web outage.
        if require_web:
            return not await (await conn.execute(
                "SELECT 1 FROM web_notification_members WHERE joined_at<=? LIMIT 1", (row["first_batch"],),
            )).fetchone()
        return True


RESULT_RECOVERY_WINDOW = timedelta(hours=48)


async def initialize_result_notification_state() -> bool:
    """Baseline past weekends, keeping recent sessions and partial deliveries pending."""
    season = datetime.now(timezone.utc).year
    try:
        schedule = await get_season_schedule_short_async(season)
    except Exception:
        logger.exception(
            "[Startup Result Baseline] schedule lookup failed season=%s; result dispatch remains disabled",
            season,
        )
        return False

    if not schedule:
        logger.error(
            "[Startup Result Baseline] empty schedule season=%s; result dispatch remains disabled",
            season,
        )
        return False

    session_states = (
        (
            "sprint_qualifying_results",
            "sprint_quali_start_utc",
            45,
            "sprint_qualifying_status",
            get_last_notified_sprint_quali_round,
            set_last_notified_sprint_quali_round,
        ),
        (
            "sprint_results",
            "sprint_start_utc",
            30,
            "sprint_status",
            get_last_notified_sprint_round,
            set_last_notified_sprint_round,
        ),
        (
            "qualifying_results",
            "quali_start_utc",
            60,
            "qualifying_status",
            get_last_notified_quali_round,
            set_last_notified_quali_round,
        ),
        (
            "race_results",
            "race_start_utc",
            120,
            "race_status",
            get_last_notified_round,
            set_last_notified_round,
        ),
    )

    try:
        for event_type, datetime_key, elapsed, status_key, getter, setter in session_states:
            event = _latest_finished_session(schedule, datetime_key, elapsed, status_key)
            if event is None:
                continue
            round_num = int(event["round"])
            previous_round = await getter(season)
            try:
                started = datetime.fromisoformat(event[datetime_key].replace('Z', '+00:00'))
                if started.tzinfo is None:
                    started = started.replace(tzinfo=timezone.utc)
            except (KeyError, ValueError, TypeError, AttributeError):
                started = None
            recent = (not event.get('is_testing') and started is not None
                      and timedelta(0) <= datetime.now(timezone.utc) - started <= RESULT_RECOVERY_WINDOW)
            if previous_round is not None and previous_round >= round_num:
                if previous_round == round_num and recent and not await _result_delivery_started(
                    event_type, season, round_num, require_web=True,
                ):
                    await setter(season, round_num - 1)
                    logger.info('[Startup Result Baseline] recovering %s without delivery receipt season=%s round=%s', event_type, season, round_num)
                continue
            if recent or await _result_delivery_started(event_type, season, round_num):
                logger.info(
                    "[Startup Result Baseline] event=%s season=%s round=%s remains pending",
                    event_type, season, round_num,
                )
                continue
            await setter(season, round_num)
            logger.info(
                "[Startup Result Baseline] event=%s season=%s skipped_backlog_through_round=%s previous=%s",
                event_type,
                season,
                round_num,
                previous_round,
            )
    except Exception:
        logger.exception(
            "[Startup Result Baseline] state update failed season=%s; result dispatch remains disabled",
            season,
        )
        return False

    logger.info("[Startup Result Baseline] ready season=%s", season)
    return True


def publishable_qualifying_results(results, *, minimum=SESSION_RESULTS_MIN_ROWS):
    return (
        qualifying_order_confirmed(results) and len(results) >= minimum
        and all(valid_classification_identity(_clean_result_text(r["driver"]), _clean_result_text(r.get("name")))
                for r in results)
    )


def _normalize_qualifying_results(results: list[dict], code_to_team: dict[str, str]) -> list[dict]:
    rows = []
    if not publishable_qualifying_results(results, minimum=1):
        return []
    for result in results:
        code = _clean_result_text(result.get("driver")).upper()
        name = _clean_result_text(result.get("name"))
        rows.append({
            "position": int(float(result["position"])),
            "code": code,
            "name": name,
            "team": code_to_team.get(code, ""),
            "display": result.get("gap") or result.get("best") or "—",
            "points": 0,
        })
    return sorted(rows, key=lambda row: row["position"])


def _normalize_sprint_results(results_df: pd.DataFrame, code_to_team: dict[str, str]) -> list[dict]:
    rows = []
    if not publishable_results(results_df, minimum=SESSION_RESULTS_MIN_ROWS):
        return rows
    for _, result in results_df.iterrows():
        position = int(float(result["Position"]))
        code = _clean_result_text(result.get("Abbreviation", "")).upper()
        given = _clean_result_text(result.get("FirstName", ""))
        family = _clean_result_text(result.get("LastName", ""))
        name = f"{given} {family}".strip() or code
        if not valid_classification_identity(code, name):
            return []
        team = _clean_result_text(result.get("TeamName", "")) or code_to_team.get(code, "")
        points = float(result["Points"])
        rows.append({
            "position": position,
            "code": code,
            "name": name,
            "team": team,
            "display": _format_session_value(result.get("Time")),
            "points": points,
        })
    return sorted(rows, key=lambda row: row["position"])


def _team_matches(favorite: str, actual: str) -> bool:
    fav = str(favorite or "").strip().lower()
    team = str(actual or "").strip().lower()
    return bool(fav and team and (fav in team or team in fav))


def _build_session_favorites_text(
    event_name: str,
    session_label: str,
    rows: list[dict],
    favorite_drivers: list[str],
    favorite_teams: list[str],
) -> str:
    by_code = {row["code"]: row for row in rows}
    sections = []
    driver_lines = []
    for raw_code in favorite_drivers:
        code = str(raw_code).upper()
        row = by_code.get(code)
        if row:
            driver_lines.append(f"• {html.escape(code)}: P{row['position']} ({html.escape(str(row['display']))})")
    if driver_lines:
        sections.append(bot_text("<b>🏎 Пилоты</b>\n") + "\n".join(driver_lines))

    team_lines = []
    for favorite_team in favorite_teams:
        team_rows = [row for row in rows if _team_matches(favorite_team, row.get("team", ""))]
        if team_rows:
            best_position = min(row["position"] for row in team_rows)
            total_points = sum(row.get("points", 0) for row in team_rows)
            suffix = bot_text(", +{{0}} очк.", f"{total_points:g}") if total_points else ""
            team_lines.append(f"• {html.escape(favorite_team)}: P{best_position}{suffix}")
    if team_lines:
        sections.append(bot_text("<b>🏁 Команды</b>\n") + "\n".join(team_lines))

    if not sections:
        return ""
    inner = "\n\n".join(sections)
    return f"🏁 {html.escape(event_name)}\n{bot_text(session_label)}\n\n<tg-spoiler>{inner}</tg-spoiler>"


async def _load_code_to_team(season: int, round_num: int) -> dict[str, str]:
    try:
        standings = await get_driver_standings_async(season, round_number=round_num)
    except Exception:
        logger.exception("Failed to load driver standings for session notification")
        return {}
    mapping = {}
    if not standings.empty and "driverCode" in standings.columns:
        for row in standings.itertuples(index=False):
            code = str(getattr(row, "driverCode", "") or "").strip().upper()
            team = str(getattr(row, "constructorName", "") or "").strip()
            if code:
                mapping[code] = team
    return mapping


async def _deliver_session_classification(
    bot: Bot,
    season: int,
    round_num: int,
    event_name: str | None,
    session_label: str,
    image_session_type: str,
    rows: list[dict],
) -> bool:
    """Queue classifications for eligible recipients and private favorite summaries."""
    if len(rows) < SESSION_RESULTS_MIN_ROWS:
        logger.warning("%s round %s is incomplete: %s rows", session_label, round_num, len(rows))
        return False

    web_route = {"QUALIFYING CLASSIFICATION": "quali-results", "SPRINT QUALIFYING CLASSIFICATION": "sprint-quali-results", "SPRINT CLASSIFICATION": "sprint-results"}[image_session_type]
    russian_name = event_name or f"Этап {round_num:02d}"
    with bot_locale("en"):
        english_name = event_name or bot_text("Этап {{0}}", f"{round_num:02d}")
        english_title = f"{english_name} · {bot_text(session_label)}"
    stored = await web_classification(season, round_num, f"{russian_name} · {session_label}", web_route, rows,
                                      english_title=english_title)

    group_chats = list(dict.fromkeys(await get_all_group_chats() or []))
    notification_users = await _subscribers("classification:")
    if not group_chats and not notification_users:
        return stored
    users_favorites = await get_users_favorites_for_notifications() if notification_users else {}

    image_rows = [{
        "pos": row["position"],
        "driver": row["name"],
        "team": row.get("team", ""),
        "gap_or_time": row.get("display", "—"),
        "points": row.get("points", 0),
        "driver_code": row["code"],
    } for row in rows]

    def _render():
        return create_f1_style_classification_image(
            event_name=event_name or bot_text("Этап {{0}}", f"{round_num:02d}"),
            session_type=image_session_type,
            rows=image_rows,
            season=season,
            favorite_driver_codes=None,
        )

    photos = {}

    async def classification_photo(language):
        if language not in photos:
            with bot_locale(language):
                photos[language] = (await asyncio.to_thread(_render)).getvalue()
        return photos[language]

    # These are enqueue checkpoints. Only telegram_deliveries confirms actual receipt.
    receipt_base = {
        "QUALIFYING CLASSIFICATION": 20000,
        "SPRINT QUALIFYING CLASSIFICATION": 20010,
        "SPRINT CLASSIFICATION": 20020,
    }[image_session_type]

    async def send_once(sender, chat_id, payload, *, receipt_part=0, **kwargs):
        key = receipt_base + receipt_part
        if await was_reminder_sent(chat_id, season, round_num, False, key):
            return None
        queued = await sender(bot, chat_id, payload, delivery_key=f'classification:{season}:{round_num}:{key}', **kwargs)
        if queued:
            await set_reminder_sent(chat_id, season, round_num, False, key)
        return queued

    logger.info(
        "[Notification Trigger] session=%s season=%s round=%s recipients=%s groups=%s",
        image_session_type,
        season,
        round_num,
        len(notification_users),
        len(group_chats),
    )
    queued_count = 0
    failed_count = 0
    recipient_ids = set()
    for user in notification_users:
        tg_id, tz = user[0], user[1] or "Europe/Moscow"
        hide_results = bool(user[5]) if len(user) > 5 else False
        recipient_ids.add(tg_id)
        language = recipient_language(user)
        with bot_locale(language):
            caption = bot_text("🏁 {{0}}: результаты на картинке.", bot_text(session_label))
            if hide_results:
                caption += bot_text(" Нажмите на спойлер, чтобы открыть.")
        queued = await send_once(
            safe_send_photo, tg_id, await classification_photo(language), caption=caption,
            parse_mode="HTML", has_spoiler=hide_results, disable_notification=is_quiet_hours(tz),
        )
        queued_count += int(bool(queued))
        failed_count += int(queued is not None and not queued)
        await asyncio.sleep(0.05)

    tz_map = {user[0]: (user[1] or "Europe/Moscow") for user in notification_users}
    languages = {user[0]: recipient_language(user) for user in notification_users}
    for tg_id, favorites in users_favorites.items():
        if tg_id not in recipient_ids:
            continue
        with bot_locale(languages.get(tg_id, "ru")):
            text = _build_session_favorites_text(
                event_name or bot_text("Этап {{0}}", f"{round_num:02d}"),
                session_label, rows, favorites.get("drivers", []), favorites.get("teams", []),
            )
        if not text:
            continue
        queued = await send_once(
            safe_send_message,
            tg_id,
            text,
            receipt_part=1,
            parse_mode="HTML",
            disable_notification=is_quiet_hours(tz_map.get(tg_id, "Europe/Moscow")),
        )
        queued_count += int(bool(queued))
        failed_count += int(queued is not None and not queued)
        await asyncio.sleep(0.05)

    group_caption = f"🏁 {session_label} — этап {round_num:02d}, сезон {season}\n\n📊 Результаты на картинке."
    for chat_id in group_chats:
        queued = await send_once(
            safe_send_photo,
            chat_id,
            await classification_photo("ru"),
            caption=group_caption,
            parse_mode="HTML",
            disable_notification=is_quiet_hours(GROUP_TIMEZONE),
        )
        queued_count += int(bool(queued))
        failed_count += int(queued is not None and not queued)
        await asyncio.sleep(0.05)

    logger.info(
        "[Queue Summary] session=%s season=%s round=%s queued=%s failed=%s",
        image_session_type, season, round_num, queued_count, failed_count,
    )
    return failed_count == 0 and stored


def race_results_ready(event, now):
    """The race post and prediction settlement must honor the same race state."""
    from app.services.reminder_status import parse_utc, session_phase

    start = parse_utc(event.get("race_start_utc"))
    if not start or start > now or event.get("is_cancelled") or event.get("is_postponed"):
        return False
    phase, estimated = session_phase(event, "race", now)
    if not estimated:
        return phase == "finished"
    # This threshold only starts polling. Publication still needs a full classification.
    return not event.get("race_status") and now >= start + timedelta(hours=9 if event.get("is_testing") else 2)


def _latest_finished_race(schedule, now):
    return max((event for event in schedule or [] if not event.get("is_testing") and race_results_ready(event, now)),
               key=lambda event: int(event.get("round") or 0), default=None)


async def check_and_notify_testing(bot: Bot):
    """Retry each test day independently without touching the GP round watermark."""
    from app.services.telegram_outbox import connection, enqueue

    now = datetime.now(timezone.utc)
    for event in await get_testing_schedule_async(now.year):
        end = datetime.fromisoformat(event["race_end_utc"])
        if event["is_cancelled"] or not end <= now < end + RESULT_RECOVERY_WINDOW:
            continue
        day = event["testing_day"]
        key = f"testing:{now.year}:{event['meeting_key']}:{day}"
        async with connection() as conn:
            saved = await (await conn.execute(
                """SELECT b.text,b.created,w.event_key AS web_key,
                          EXISTS(SELECT 1 FROM web_notification_members WHERE joined_at<=b.created) AS audience
                   FROM telegram_delivery_batches b
                   LEFT JOIN web_notification_events w USING(event_key) WHERE b.event_key=?""", (key,)
            )).fetchone()
        title = f"🧪 Итоги предсезонных тестов · День {day}"
        en_title = f"🧪 Pre-season testing results · Day {day}"
        if saved:
            if saved["web_key"] or not saved["audience"]:
                continue
            # Only the heading is localized. Reuse the exact location and podium sent to Telegram.
            body = saved["text"].partition("\n")[2]
            published = saved["created"]
        else:
            results, _ = await get_testing_results_async(now.year, day)
            if len(results) < 3:
                continue
            podium = "\n".join(
                f"{medal} {row.Abbreviation} · {_format_session_value(row.Time)}"
                for medal, row in zip(("🥇", "🥈", "🥉"), results.itertuples())
            )
            location = html.escape(event["location"])
            body = f"📍 {location}\n\n{podium}"
            text = f"<b>{title}</b>\n{body}"
            english = f"<b>{en_title}</b>\n{body}"
            visible, hidden = [], []
            for user in await _subscribers(key):
                (hidden if len(user) > 5 and user[5] else visible).append(user)
            visible.extend((chat, GROUP_TIMEZONE) for chat in await get_all_group_chats() or [])
            expires = (end + RESULT_RECOVERY_WINDOW).timestamp()
            async with connection() as conn:
                await conn.execute("BEGIN IMMEDIATE")
                await enqueue(key, text, None, visible, expires, english=(english, None), transaction=conn)
                if hidden:
                    spoiler = f"<tg-spoiler>{podium}</tg-spoiler>"
                    await enqueue(key + ":spoiler", text.replace(podium, spoiler), None, hidden, expires,
                                  english=(english.replace(podium, spoiler), None), transaction=conn)
                await conn.commit()
            published = now.timestamp()
        await publish_web(key, title, body, "/notifications", english=(en_title, body), published_at=published)


async def check_and_send_results(bot: Bot):
    now = datetime.now(timezone.utc)
    season = now.year
    last_notified = await get_last_notified_round(season)
    finished_event = _latest_finished_race(await get_season_schedule_short_async(season), now)
    if not finished_event:
        return
    round_num = finished_event["round"]
    if last_notified and last_notified >= round_num:
        return

    # === ЛОГИКА ДЛЯ ГОНОК: картинка + текст по избранным под спойлером ===
    logger.info("[Result Ingestion] event=race_results season=%s round=%s", season, round_num)
    results_df = await get_race_results_async(season, round_num)
    if not publishable_results(results_df, minimum=RACE_RESULTS_MIN_ROWS):
        logger.warning("Race round %s is incomplete; will retry.", round_num)
        return

    group_chats = await get_all_group_chats()
    notifications_users = await _subscribers("race-photo:")
    if not group_chats and not notifications_users and not await has_web_members():
        await set_last_notified_round(season, round_num)
        return

    delivery_key = f"race-photo:{season}:{round_num}"
    published_at = None
    if db.conn:
        # A web retry must not render or requeue cards already persisted for Telegram.
        async with db.session(timeout=30) as conn:
            queued_cards = await (await conn.execute(
                """SELECT d.telegram_id,b.created FROM telegram_deliveries d
                   JOIN telegram_delivery_batches b USING(event_key) WHERE d.event_key LIKE ?""",
                (delivery_key + ":%",),
            )).fetchall()
        if queued_cards:
            published_at = min(row["created"] for row in queued_cards)
            queued_ids = {row["telegram_id"] for row in queued_cards}
            notifications_users = [user for user in notifications_users if user[0] not in queued_ids]
            group_chats = [chat for chat in group_chats if chat not in queued_ids]
    users_favorites = await get_users_favorites_for_notifications() if notifications_users else {}

    # Картинка с общими результатами (без звёздочек для избранных — одна картинка на всех)
    race_info = finished_event
    results_df = results_df.sort_values("Position", key=pd.to_numeric)

    try:
        driver_standings = await get_driver_standings_async(season, round_number=round_num)
    except Exception:
        logger.exception("Failed to load driver standings while preparing race notification")
        driver_standings = pd.DataFrame()
    try:
        constructor_standings = await asyncio.wait_for(get_constructor_standings_async(season, round_number=round_num), timeout=10)
    except Exception:
        logger.warning('Constructor totals unavailable for race notification')
        constructor_standings = pd.DataFrame()
    code_to_team: dict[str, str] = {}
    if not driver_standings.empty and "driverCode" in driver_standings.columns:
        for row in driver_standings.itertuples(index=False):
            c = str(getattr(row, "driverCode", "") or "").strip().upper()
            team = str(getattr(row, "constructorName", "") or "").strip()
            if c:
                code_to_team[c] = team

    min_time_sec: float | None = None
    time_secs: list[float] = []
    has_time = "Time" in results_df.columns
    if has_time:
        for _, row in results_df.iterrows():
            t = row.get("Time")
            if t is not None and pd.notna(t):
                try:
                    sec = pd.to_timedelta(t).total_seconds()
                    if sec > 0:
                        time_secs.append(sec)
                except Exception:
                    pass
        min_time_sec = min(time_secs) if time_secs else None

    rows_for_image: list[dict] = []
    for _, row in results_df.head(22).iterrows():
        pos = int(float(row["Position"]))
        code = _clean_result_text(row["Abbreviation"]).upper()
        given = _clean_result_text(row.get("FirstName"))
        family = _clean_result_text(row.get("LastName"))
        full_name = f"{given} {family}".strip() or code
        team = _clean_result_text(row.get("TeamName")) or code_to_team.get(code, "")

        gap_str = "-"
        if has_time and min_time_sec is not None:
            t = row.get("Time")
            if t is not None and pd.notna(t):
                try:
                    sec = pd.to_timedelta(t).total_seconds()
                    if sec > 0:
                        if sec <= min_time_sec:
                            h, m = int(sec // 3600), int((sec % 3600) // 60)
                            s = sec % 60
                            gap_str = f"{h}:{m:02d}:{s:05.2f}" if h > 0 else f"{m}:{s:05.2f}"
                        else:
                            gap_str = f"+{sec - min_time_sec:.3f}"
                except Exception:
                    pass

        rows_for_image.append({
            "pos": pos,
            "driver": full_name,
            "team": team,
            "gap_or_time": gap_str,
            "points": float(row["Points"]),
            "driver_code": code,
        })

    if len(rows_for_image) < RACE_RESULTS_MIN_ROWS:
        logger.warning(
            "⚠️ Race results for round %s are incomplete (%s rows), will retry later.",
            round_num,
            len(rows_for_image),
        )
        return

    logger.info(
        "[Notification Trigger] event=race_results season=%s round=%s rows=%s",
        season,
        round_num,
        len(rows_for_image),
    )

    event_name = race_info.get("event_name", "Гран-при") or "Гран-при"

    def _render_race_image(fav_codes: set[str] | None = None):
        return create_f1_style_classification_image(
            event_name=race_info.get("event_name") or bot_text("Гран-при"),
            session_type="RACE CLASSIFICATION",
            rows=rows_for_image,
            season=season,
            favorite_driver_codes=fav_codes,
        )

    use_rich = rich_enabled()
    # Rich and ordinary sends share one rendered image per recipient language.
    photos = {}

    async def race_photo(language):
        if language not in photos:
            with bot_locale(language):
                photos[language] = (await asyncio.to_thread(_render_race_image)).getvalue()
        return photos[language]

    with bot_locale("en"):
        english_name = race_info.get("event_name") or bot_text("Гран-при")
        english_title = f"{english_name} · {bot_text('Итоги гонки')}"
    stored = await web_classification(season, round_num, f"{event_name} · Итоги гонки", "race-results", [
        {"position": str(row.get("Position", "—")), "code": str(row.get("Abbreviation", "")),
         "name": str(row.get("FullName", row.get("Abbreviation", ""))), "team": str(row.get("TeamName", "")),
         "points": row.get("Points"), "data_complete": bool(row.get("DataComplete", True))} for _, row in results_df.iterrows()
    ], english_title=english_title, published_at=published_at)

    queued_count = 0
    failed_count = 0
    keyboards = {}
    # Save the verified podium outside Telegram kwargs. A later source outage
    # must not leave the original card without a factual recap.
    podium = [row["driver_code"] for row in rows_for_image[:3]]
    for user in notifications_users:
        tg_id, tz = user[0], user[1] or "Europe/Moscow"
        hide_results = bool(user[5]) if len(user) > 5 else False
        language = recipient_language(user)
        with bot_locale(language):
            personal_event = race_info.get("event_name") or bot_text("Гран-при")
            if language not in keyboards:
                keyboards[language] = await race_results_buttons(bot, race_info, season, round_num, language)
            results_keyboard = keyboards[language]
            photo_bytes_generic = await race_photo(language)
            favorites = favorites_text(rows_for_image, users_favorites.get(tg_id, {}), driver_standings, constructor_standings, round_num=round_num)
            header = bot_text('🏁 <b>Итоги гонки · {{0}}</b>', html.escape(personal_event))
            details = f'<tg-spoiler>{html.escape(favorites)}</tg-spoiler>' if favorites else ''
            caption = header + ('\n\n' + details if details and len(details.encode("utf-16-le")) // 2 <= 760 else '')
            if use_rich and not hide_results and not (len(user) > 8 and user[8]):
                personal_card = race_card(
                    personal_event, season, round_num, rows_for_image,
                    photo=BufferedInputFile(photo_bytes_generic, filename=f'race-{season}-{round_num}.png'),
                    favorites=favorites,
                )
                queued = await queued_rich_message(
                    bot, tg_id, personal_card, caption,
                    delivery_key=delivery_key, recap_podium=podium,
                    reply_markup=results_keyboard, disable_notification=is_quiet_hours(tz),
                )
            else:
                queued = await safe_send_photo(
                    bot,
                    tg_id,
                    photo_bytes_generic,
                    delivery_key=delivery_key, recap_podium=podium,
                    caption=caption,
                    parse_mode="HTML",
                    has_spoiler=hide_results,
                    reply_markup=results_keyboard,
                    disable_notification=is_quiet_hours(tz),
                )
        if queued:
            queued_count += 1
        else:
            failed_count += 1
        await asyncio.sleep(0.05)

    # === Public group classification, with private personal callbacks ===
    if group_chats:
        with bot_locale("ru"):
            photo_bytes_generic = await race_photo("ru")
            card = race_card(event_name, season, round_num, rows_for_image,
                             photo=BufferedInputFile(photo_bytes_generic, filename=f'race-{season}-{round_num}.png'))
            fallback = race_fallback(event_name, season, round_num, [])
            group_keyboard = personal_buttons(season, round_num)
            group_caption = f"🏁 {html.escape(event_name)} — этап {round_num}, сезон {season}\n\n📊 Результаты на картинке."
    for chat_id in group_chats:
        if use_rich:
            queued = await queued_rich_message(
                bot, chat_id, card, fallback,
                delivery_key=delivery_key,
                reply_markup=group_keyboard,
                disable_notification=is_quiet_hours(GROUP_TIMEZONE),
            )
        else:
            queued = await safe_send_photo(
                bot, chat_id, photo_bytes_generic,
                delivery_key=delivery_key,
                caption=group_caption,
                parse_mode="HTML",
                reply_markup=group_keyboard,
                disable_notification=is_quiet_hours(GROUP_TIMEZONE),
            )
        if queued:
            queued_count += 1
        else:
            failed_count += 1
        await asyncio.sleep(0.05)

    if failed_count == 0 and stored:
        await set_last_notified_round(season, round_num)
        logger.info(
            "[Queue Summary] event=race_results season=%s round=%s queued=%s",
            season,
            round_num,
            queued_count,
        )
    else:
        logger.warning(f"⚠️ Race results enqueue failed for round {round_num}, will retry.")


async def race_results_buttons(bot, event, season, round_num, language):
    is_en = language == "en"
    buttons = [
        ("Results and recap" if is_en else "Итоги и разбор", "/race-results",
         {"season": season, "round": round_num, "mode": "archive"}),
    ]
    deadline = _voting_closes_at(event)
    if deadline and datetime.now(timezone.utc) < deadline:
        buttons.append(("Rate the race" if is_en else "Оценить гонку", "/voting",
                        {"season": season, "round": round_num}))
    return personal_buttons(season, round_num, await destination_buttons(bot, buttons))


RECAP_FALLBACK_AFTER = timedelta(hours=6)


def _recap_edit(action, summary, header, keyboard, spoiler):
    """Preserve the original transport, including rich cards and their text fallback."""
    original = action["kwargs"]
    if action["method"] == "send_rich_message":
        from aiogram.types import InputRichBlockParagraph, RichTextSpoiler
        plain = html.unescape(re.sub(r"<[^>]*>", "", summary)).strip()
        paragraph = InputRichBlockParagraph(text=RichTextSpoiler(text=plain) if spoiler else plain)
        card = original["rich_message"]
        blocks = [*card["blocks"], paragraph.model_dump(exclude_none=True)]
        return "edit_message_text", {"rich_message": {**card, "blocks": blocks}, "reply_markup": keyboard}
    photo = action["method"] == "send_photo"
    if not photo and action["method"] != "send_message":
        return None
    field = "caption" if photo else "text"
    text = (original.get(field) or header) + summary
    limit = 1024 if photo else 4096
    if len(text.encode("utf-16-le")) // 2 > limit:
        text = header + summary
    if len(text.encode("utf-16-le")) // 2 > limit:
        text = summary.strip()
    if len(text.encode("utf-16-le")) // 2 > limit:
        return None
    return ("edit_message_caption" if photo else "edit_message_text",
            {field: text, "parse_mode": "HTML", "reply_markup": keyboard})


async def _legacy_recap_podium(season, round_num):
    """Cards queued by earlier versions did not store their verified podium."""
    try:
        frame = await asyncio.wait_for(get_race_results_async(season, round_num), timeout=15)
        if publishable_results(frame):
            return frame.sort_values("Position", key=pd.to_numeric)["Abbreviation"].head(3).tolist()
    except Exception:
        logger.warning("Podium unavailable for %s/%s", season, round_num, exc_info=True)
    return []


def _podium_caption(podium, language, spoiler):
    if not podium:
        return ""
    title = "Podium" if language == "en" else "Подиум"
    details = html.escape(" · ".join(f"{i}. {code}" for i, code in enumerate(podium, 1)))
    return f"\n\n<b>{title}</b>\n" + (f"<tg-spoiler>{details}</tg-spoiler>" if spoiler else details)


async def check_and_notify_race_recap(bot: Bot):
    """Update each opted-in card independently. Keep waiting for outstanding receipts."""
    from app.services.telegram_outbox import connection

    now = datetime.now(timezone.utc)
    season = now.year
    event = _latest_finished_race(await get_season_schedule_short_async(season), now)
    if not event or event.get("is_testing"):
        return
    start = datetime.fromisoformat(event["race_start_utc"].replace("Z", "+00:00"))
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    expires = start + timedelta(hours=48)
    if now >= expires:
        return
    fallback_due = now >= start + RECAP_FALLBACK_AFTER
    round_num = event["round"]
    if (await get_last_notified_recap_round(season) or 0) >= round_num:
        return
    all_queued = (await get_last_notified_round(season) or 0) >= round_num
    prefix = f"race-photo:{season}:{round_num}:"
    edit_prefix = f"race-recap-edit:{season}:{round_num}:"
    async with connection() as conn:
        recipients = await (await conn.execute(
            """SELECT u.telegram_id,u.timezone,u.language,u.results_spoiler,d.message_id,d.status,p.payload
               FROM telegram_deliveries d JOIN users u ON u.telegram_id=d.telegram_id
               JOIN delivery_payloads p USING(event_key)
               WHERE d.event_key>=? AND d.event_key<? AND u.archived_at IS NULL
                 AND u.race_recap_enabled=1 AND (u.notification_topics & 1) != 0
                 AND (u.notification_channel IS NULL OR u.notification_channel='telegram')
                 AND d.status IN ('sent', 'pending', 'retry', 'sending')
                 AND NOT EXISTS (SELECT 1 FROM telegram_delivery_batches b WHERE b.event_key=? || d.telegram_id)""",
            (prefix, prefix[:-1] + ';', edit_prefix),
        )).fetchall()

    recaps = {}
    legacy_podium = None
    favorites = {}
    if any(user["status"] == "sent" for user in recipients):
        try:
            favorites = await get_users_favorites_for_notifications()
        except Exception:
            logger.warning("Could not personalize race recap for %s/%s", season, round_num, exc_info=True)
    for user in recipients:
        if user["status"] != "sent" or not user["message_id"]:
            all_queued = False
            continue
        language = user["language"] or "ru"
        uid = user["telegram_id"]
        try:
            action = json.loads(user["payload"])["actions"][-1]
            with bot_locale(language):
                if language not in recaps:
                    try:
                        recaps[language] = await asyncio.wait_for(get_race_recap(season, round_num), timeout=15)
                    except Exception:
                        logger.warning("Recap source unavailable for %s/%s", season, round_num, exc_info=True)
                        recaps[language] = {}
                recap = recaps[language]
                full = recap.get("status") == "ready" and recap.get("commentary", {}).get("status") == "ready"
                if not full and not fallback_due:
                    all_queued = False
                    continue
                spoiler = bool(user["results_spoiler"])
                personal = personalize_recap(recap, favorites.get(uid, {}).get("drivers", []))
                summary = recap_caption(personal, spoiler=spoiler)
                if not summary and fallback_due:
                    podium = action.get("recap_podium")
                    if not podium and legacy_podium is None:
                        legacy_podium = await _legacy_recap_podium(season, round_num)
                    summary = _podium_caption(podium or legacy_podium, language, spoiler)
                if not summary:
                    all_queued = False
                    continue
                label = "Race results" if language == "en" else "Итоги гонки"
                header = f"<b>{label} · {html.escape(event.get('event_name') or 'Grand Prix')}</b>"
                keyboard = await race_results_buttons(bot, event, season, round_num, language)
                edit = _recap_edit(action, summary, header, keyboard, spoiler)
                if not edit:
                    all_queued = False
                    continue
                method, kwargs = edit
                await queue_actions(
                    f"{edit_prefix}{uid}",
                    [{"method": method, "kwargs": encode({"message_id": user["message_id"], **kwargs})}],
                    [(uid, user["timezone"])], expires.timestamp(),
                )
        except Exception:
            all_queued = False
            logger.exception("Could not queue recap for %s/%s", season, round_num)
    if all_queued:
        await set_last_notified_recap_round(season, round_num)


async def check_and_notify_quali(bot: Bot) -> bool:
    """Отправляет полную квалификацию и отдельное сообщение по избранному."""
    season = datetime.now(timezone.utc).year
    logger.info("[Result Ingestion] event=qualifying_results season=%s", season)
    schedule = await get_season_schedule_short_async(season)
    race_info = _latest_finished_session(schedule, "quali_start_utc", 60, "qualifying_status")
    if race_info is None:
        return True
    expected_round = int(race_info["round"])
    last_notified = await get_last_notified_quali_round(season)
    if last_notified is not None and last_notified >= expected_round:
        return True
    data = await get_quali_for_round_async(season, expected_round)
    if not data or data[0] is None:
        return False

    round_num, results = data
    if round_num != expected_round:
        logger.warning("Qualifying feed returned round %s, expected %s; will retry", round_num, expected_round)
        return False

    code_to_team = await _load_code_to_team(season, round_num)
    normalized_rows = _normalize_qualifying_results(results, code_to_team)
    if len(normalized_rows) < SESSION_RESULTS_MIN_ROWS:
        logger.warning(
            "⚠️ Quali results for round %s have missing drivers or incomplete rows; will retry.",
            round_num,
        )
        return False

    event_name = (race_info or {}).get("event_name")

    # Кэш для веб-апа: одни и те же результаты до следующей квалы/гонки
    def _segment(pos: int) -> str:
        return "Q3" if pos <= 10 else ("Q2" if pos <= 16 else "Q1")
    cache_payload = {
        "season": season,
        "round": round_num,
        "race_info": race_info,
        "results": [
            {
                "position": r.get("position", 0),
                "driver": r.get("driver", ""),
                "name": r.get("name", ""),
                "best": r.get("best", "-"),
                "segment": _segment(r.get("position", 0)),
            }
            for r in results
        ],
    }
    await set_cached_quali_results(season, cache_payload)

    queued = await _deliver_session_classification(
        bot,
        season,
        round_num,
        event_name,
        "Квалификация",
        "QUALIFYING CLASSIFICATION",
        normalized_rows,
    )
    if queued:
        await set_last_notified_quali_round(season, round_num)
    else:
        logger.warning(f"⚠️ Quali results enqueue failed for round {round_num}, will retry.")
    return queued


async def check_and_notify_sprint_quali(bot: Bot) -> bool:
    season = datetime.now(timezone.utc).year
    schedule = await get_season_schedule_short_async(season)
    event = _latest_finished_session(
        schedule,
        "sprint_quali_start_utc",
        45,
        "sprint_qualifying_status",
    )
    if event is None:
        return True
    round_num = int(event["round"])
    last_notified = await get_last_notified_sprint_quali_round(season)
    if last_notified is not None and last_notified >= round_num:
        return True

    logger.info(
        "[Result Ingestion] event=sprint_qualifying_results season=%s round=%s",
        season,
        round_num,
    )
    results = await get_sprint_quali_results_async(season, round_num, limit=100)
    code_to_team = await _load_code_to_team(season, round_num)
    normalized_rows = _normalize_qualifying_results(results, code_to_team)
    if len(normalized_rows) < SESSION_RESULTS_MIN_ROWS:
        logger.warning("Sprint qualifying round %s is incomplete; will retry.", round_num)
        return False

    queued = await _deliver_session_classification(
        bot,
        season,
        round_num,
        event.get("event_name"),
        "Спринт-квалификация",
        "SPRINT QUALIFYING CLASSIFICATION",
        normalized_rows,
    )
    if queued:
        await set_last_notified_sprint_quali_round(season, round_num)
    return queued


async def check_and_notify_sprint(bot: Bot) -> bool:
    season = datetime.now(timezone.utc).year
    schedule = await get_season_schedule_short_async(season)
    event = _latest_finished_session(schedule, "sprint_start_utc", 30, "sprint_status")
    if event is None:
        return True
    round_num = int(event["round"])
    last_notified = await get_last_notified_sprint_round(season)
    if last_notified is not None and last_notified >= round_num:
        return True

    logger.info("[Result Ingestion] event=sprint_results season=%s round=%s", season, round_num)
    results_df = await get_sprint_results_async(season, round_num)
    code_to_team = await _load_code_to_team(season, round_num)
    normalized_rows = _normalize_sprint_results(results_df, code_to_team)
    if len(normalized_rows) < SESSION_RESULTS_MIN_ROWS:
        logger.warning("Sprint round %s is incomplete; will retry.", round_num)
        return False

    queued = await _deliver_session_classification(
        bot,
        season,
        round_num,
        event.get("event_name"),
        "Спринт",
        "SPRINT CLASSIFICATION",
        normalized_rows,
    )
    if queued:
        await set_last_notified_sprint_round(season, round_num)
    return queued


RESULT_NOTIFICATION_HANDLERS = {
    "testing_results": "check_and_notify_testing",
    "sprint_qualifying_results": "check_and_notify_sprint_quali",
    "sprint_results": "check_and_notify_sprint",
    "qualifying_results": "check_and_notify_quali",
    "race_results": "check_and_send_results",
    "voting_invite": "check_and_notify_voting_invite",
    "race_recap": "check_and_notify_race_recap",
}


async def check_and_send_session_results(bot: Bot) -> None:
    """Poll every result event independently so one unavailable feed cannot block another."""
    for event_type, handler_name in RESULT_NOTIFICATION_HANDLERS.items():
        try:
            logger.info("[Result Ingestion] pipeline_poll event=%s", event_type)
            handler = globals()[handler_name]
            await handler(bot)
        except Exception:
            logger.exception("Result notification pipeline failed for event=%s", event_type)


# --- ЗАДАЧА 4: ИТОГИ ГОЛОСОВАНИЯ (3 дня после гонки) ---

DRIVER_VOTING_DAYS = 3
VOTING_RESULTS_NOTIFY_KEY = 10000


def _voting_closes_at(event: dict) -> datetime | None:
    from app.utils.voting_window import voting_closes_at
    return voting_closes_at(event)


VOTING_INVITE_DELAY = timedelta(hours=1)


async def _race_publication_time(season, round_num):
    stage = f"{season}:{round_num}"
    async with db.session(timeout=30) as conn:
        row = await (await conn.execute(
            """SELECT MIN(published) FROM (
                   SELECT created AS published FROM telegram_delivery_batches WHERE event_key LIKE ?
                   UNION ALL SELECT created_at FROM web_notification_events WHERE event_key=?
               ) AS publications""", (f"race-photo:{stage}:%", f"{stage}:race-results"),
        )).fetchone()
    return datetime.fromtimestamp(row[0], timezone.utc) if row[0] is not None else None


async def check_and_notify_voting_invite(bot: Bot):
    """Offer one spoiler-free invitation while the vote is open, including after a restart."""
    from app.services.reminder_status import parse_utc, session_phase
    from app.services.telegram_outbox import enqueue

    now = datetime.now(timezone.utc)
    for season in sorted({now.year, (now - timedelta(days=3)).year}):
        event = _latest_finished_race(await get_season_schedule_short_async(season), now)
        if not event or event.get("is_testing") or not event.get("round"):
            continue
        closes = _voting_closes_at(event)
        if not closes or now >= closes:
            continue
        round_num = int(event["round"])
        if (await get_last_notified_voting_invite_round(season) or 0) >= round_num:
            continue
        published = await _race_publication_time(season, round_num)
        if published:
            if now < published + VOTING_INVITE_DELAY:
                continue
        else:
            # There may be subscribers to voting but none to race results.
            if (session_phase(event, "race", now)[0] != "finished"
                    or now < parse_utc(event["race_start_utc"]) + timedelta(hours=3)
                    or (await get_last_notified_round(season) or 0) < round_num):
                continue
        if not publishable_results(await get_race_results_async(season, round_num)):
            continue
        key = f"voting-invite:{season}:{round_num}"
        users = [(user[0], user[1]) for user in await _subscribers(key) if user[0] > 0]
        if not users and not await has_web_members():
            continue
        name = html.escape(event.get("event_name") or "Grand Prix")
        path = f"/voting?season={season}&round={round_num}"
        stored = await publish_web(
            key, "Голосование открыто", f"{name} · Оцените гонку и выберите пилота дня.", path,
            english=("Voting is open", f"{name} · Rate the race and choose your Driver of the Day."),
            expires=closes.timestamp(),
        )
        if users:
            async def message(language):
                with bot_locale(language):
                    text = bot_text(
                        "🗳 <b>Приглашаем на голосование!</b>\n\n🏁 {{0}}.\n\n"
                        "Оцените этап по 5-балльной шкале и выберите пилота дня — нажмите кнопку ниже, чтобы открыть голосование в Mini App.",
                        name,
                    )
                    keyboard = await mini_app_button(bot, bot_text("🗳 Оценить этап"), "/voting",
                                                     season=season, round=round_num)
                    return text, keyboard

            text, keyboard = await message("ru")
            await enqueue(key, text, keyboard, users, closes.timestamp(), english=await message("en"))
        if stored:
            await set_last_notified_voting_invite_round(season, round_num)


async def check_and_notify_voting_results(bot: Bot, *, not_before: datetime | None = None) -> None:
    """
    Сразу после закрытия трёхдневного окна отправляем итоги голосования:
    «По мнению нашего сообщества этап оценили на: X. Лучшим пилотом стал: Y.»
    """
    season = datetime.now(timezone.utc).year
    schedule = await get_season_schedule_short_async(season)
    if not schedule:
        return

    last_notified = await get_last_notified_voting_round(season)
    now_utc = datetime.now(timezone.utc)
    users = await _subscribers("voting-results:")
    tz_map = {u[0]: (u[1] or "Europe/Moscow") for u in users}
    languages = {u[0]: recipient_language(u) for u in users}
    for chat_id in await get_all_group_chats() or []:
        tz_map.setdefault(chat_id, GROUP_TIMEZONE)

    for event in sorted(schedule, key=lambda row: int(row.get("round") or 0)):
        if event.get("is_cancelled"):
            continue
        round_num = event.get("round")
        if not round_num:
            continue
        if last_notified is not None and round_num < last_notified:
            continue

        voting_closes_at = _voting_closes_at(event)
        if voting_closes_at is None or now_utc < voting_closes_at:
            continue
        missed_at_startup = not_before is not None and voting_closes_at < not_before
        recent = now_utc - voting_closes_at <= RESULT_RECOVERY_WINDOW
        if round_num == last_notified:
            # Older workers advanced the watermark even when no post was queued.
            if not (missed_at_startup and recent) or await _result_delivery_started(
                "voting_results", season, round_num, require_web=True,
            ):
                continue
        if missed_at_startup and not recent:
            # Old voting results are not a startup digest.
            await set_last_notified_voting_round(season, round_num)
            continue
        if not tz_map and not await has_web_members():
            continue

        event_name = event.get("event_name", "Гран-при")
        avg_rating, race_count = await get_race_avg_for_round(season, round_num)
        driver_winner, driver_count = await get_driver_vote_winner(season, round_num)

        if race_count == 0 and driver_count == 0:
            await set_last_notified_voting_round(season, round_num)
            continue

        rating_str = f"{avg_rating:.1f} ★" if avg_rating is not None and race_count > 0 else "—"
        if driver_winner and driver_count > 0:
            try:
                driver_str = await get_driver_full_name_async(season, round_num, driver_winner)
            except Exception:
                logger.exception(
                    "Failed to resolve driver name for voting results: season=%s round=%s code=%s",
                    season,
                    round_num,
                    driver_winner,
                )
                driver_str = driver_winner
        else:
            driver_str = "не выбран"

        def count_word(count: int, one: str, few: str, many: str) -> str:
            return one if count % 10 == 1 and count % 100 != 11 else (
                few if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14 else many
            )

        text = (
            f"🗳 <b>Итоги голосования</b>\n\n"
            f"🏁 {html.escape(str(event_name))} (этап {round_num})\n\n"
            f"Оценка гонки: <b>{rating_str}</b> ({race_count} {count_word(race_count, 'оценка', 'оценки', 'оценок')})\n"
            f"Лидер голосования за пилота: <b>{html.escape(str(driver_str))}</b> ({driver_count} {count_word(driver_count, 'голос', 'голоса', 'голосов')} за него)\n\n"
            "Это мнение проголосовавших, а не официальный результат этапа."
        )

        with bot_locale("en"):
            english_text = bot_text(
                "🗳 <b>Итоги голосования</b>\n\n🏁 {{0}} (этап {{1}})\n\n"
                "Оценка гонки: <b>{{2}}</b> ({{3}})\nЛидер голосования за пилота: <b>{{4}}</b> ({{5}} за него)\n\n"
                "Это мнение проголосовавших, а не официальный результат этапа.",
                html.escape(event.get("event_name") or bot_text("Гран-при")), str(round_num), rating_str,
                f"{race_count} {'rating' if race_count == 1 else 'ratings'}",
                html.escape(bot_text(driver_str)),
                f"{driver_count} {'vote' if driver_count == 1 else 'votes'}",
            )
        stored = await publish_web(f"voting-results:{season}:{round_num}", "Итоги голосования", text,
                                   f"/voting?season={season}&round={round_num}", english=("Voting results", english_text))
        queued_count = 0
        for tg_id in tz_map:
            tz_name = tz_map[tg_id]
            if await was_reminder_sent(tg_id, season, round_num, False, VOTING_RESULTS_NOTIFY_KEY):
                continue

            quiet = is_quiet_hours(tz_name)
            message = english_text if languages.get(tg_id) == "en" else text
            if await safe_send_message(bot, tg_id, message, parse_mode="HTML", disable_notification=quiet, delivery_key=f'voting-results:{season}:{round_num}'):
                queued_count += 1
                await set_reminder_sent(tg_id, season, round_num, False, VOTING_RESULTS_NOTIFY_KEY)
            await asyncio.sleep(0.05)

        if queued_count > 0:
            logger.info("[Queue Summary] event=voting season=%s round=%s queued=%s", season, round_num, queued_count)
        else:
            logger.info(
                "Voting results for %s had no new queue entries.",
                event_name,
            )

        all_users_notified = True
        for tg_id in tz_map:
            if not await was_reminder_sent(tg_id, season, round_num, False, VOTING_RESULTS_NOTIFY_KEY):
                all_users_notified = False
                break

        if all_users_notified and stored:
            await set_last_notified_voting_round(season, round_num)
        return
