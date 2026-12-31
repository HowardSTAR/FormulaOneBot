"""Persist session revisions and announce material changes once per delivery channel."""
import html
from datetime import datetime, timedelta, timezone

from app.services.reminder_status import parse_utc, session_phase
from app.session_reminders import SESSION_BITS

SCHEMA = """
CREATE TABLE IF NOT EXISTS session_reminder_schedule (
 season INTEGER NOT NULL, round INTEGER NOT NULL, kind TEXT NOT NULL,
 starts REAL, cancelled INTEGER NOT NULL CHECK(cancelled IN (0,1,2)), revision INTEGER NOT NULL DEFAULT 0,
 announced INTEGER NOT NULL DEFAULT 0, changed REAL NOT NULL,
 previous_start REAL,
 PRIMARY KEY(season, round, kind)
);
"""


async def observe(season, schedule, now):
    from app.services.telegram_outbox import connection

    snapshots = []
    for event in schedule:
        if not event.get("round") or (event.get("is_testing") and not event.get("testing_day")):
            continue
        for kind in SESSION_BITS:
            if event.get("is_testing") and kind != "race":
                continue
            start = parse_utc(event.get(f"{kind}_start_utc"))
            phase = session_phase(event, kind, now)[0]
            cancelled = {"cancelled": 1, "postponed": 2}.get(phase, 0)
            if start or cancelled:
                snapshots.append((season, event["round"], kind, start.timestamp() if start else None,
                                  int(cancelled), now.timestamp()))
    async with connection() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        await conn.executemany(
            """INSERT INTO session_reminder_schedule(season,round,kind,starts,cancelled,changed)
               VALUES(?,?,?,?,?,?) ON CONFLICT(season,round,kind) DO UPDATE SET
               previous_start=session_reminder_schedule.starts,
               starts=COALESCE(excluded.starts,session_reminder_schedule.starts), cancelled=excluded.cancelled,
               revision=session_reminder_schedule.revision+1, changed=excluded.changed
               WHERE session_reminder_schedule.changed<=excluded.changed AND
                 (session_reminder_schedule.cancelled<>excluded.cancelled OR
                  (excluded.starts IS NOT NULL AND session_reminder_schedule.starts IS DISTINCT FROM excluded.starts))""",
            snapshots,
        )
        rows = await (await conn.execute("SELECT * FROM session_reminder_schedule WHERE season=?", (season,))).fetchall()
        await conn.commit()
    return {(row["round"], row["kind"]): row for row in rows}


def reminder_key(season, round_num, kind, minutes, snapshot=None):
    revision = snapshot["revision"] if snapshot else 0
    return f"reminder:{season}:{round_num}:{kind}:{minutes}" + (f":v{revision}" if revision else "")


async def closing_session(conn, season, round_num, suffix):
    """Resolve the actual cutoff independently of the queued message's old timestamp."""
    from app.services.prediction_service import get_prediction_window, race_day_prediction_exception

    rows = await (await conn.execute(
        """SELECT kind,starts,cancelled,revision FROM session_reminder_schedule
           WHERE season=? AND round=? AND kind IN ('quali','sprint_quali','race')""",
        (season, round_num),
    )).fetchall()
    sessions = {row["kind"]: row for row in rows}
    quali = sessions.get("quali")
    if quali and quali["cancelled"]:
        return quali
    if suffix[:1] == ["sprint"]:
        return sessions.get("sprint_quali")
    race = sessions.get("race")
    if race and race["starts"]:
        event = {"round": round_num, "race_start_utc": datetime.fromtimestamp(race["starts"], timezone.utc).isoformat()}
        if race_day_prediction_exception(event):
            _, deadline = get_prediction_window(event)
            return dict(race, starts=deadline.timestamp())
    return quali


def closing_current(session, suffix, expires):
    if not session:
        return True
    revision = next((int(part[1:]) for part in suffix if part.startswith("v") and part[1:].isdigit()), 0)
    return not session["cancelled"] and session["revision"] == revision and session["starts"] == expires


async def current_delivery(conn, key, expires=None):
    # Telegram closing alerts also check for merged reminders in telegram_deadline_guard.
    parts = key.replace("prediction:open:", "prediction-open:", 1).split(":")
    if parts[0] in {"prediction-open", "prediction-closing"} and expires and len(parts) >= 3:
        session = await closing_session(conn, *parts[1:3], parts[3:])
        return closing_current(session, parts[3:], expires)
    if len(parts) < 5 or parts[0] not in {"reminder", "schedule-change"}:
        return True
    revision = next((int(part[1:]) for part in parts[4:] if part.startswith("v") and part[1:].isdigit()), 0)
    row = await (await conn.execute(
        "SELECT starts,cancelled,revision FROM session_reminder_schedule WHERE season=? AND round=? AND kind=?", parts[1:4],
    )).fetchone()
    if not row:
        return True
    if parts[0] == "schedule-change":
        return revision == row["revision"]
    return not row["cancelled"] and revision == row["revision"] and (
        expires is None or row["starts"] is None or abs(row["starts"] - expires) < 1
    )


async def announce(season, schedule, snapshots, now):
    from app.services.delivery_adapters import queued_message
    from app.services.session_alerts import SESSION_LABELS
    from app.services.telegram_outbox import connection
    from app.services.web_notifications import publish
    from app.session_reminders import reminder_intervals
    from app.utils.time_tools import format_race_time
    from app.utils.localized_text import bot_locale

    events = {event.get("round"): event for event in schedule}
    for (round_num, kind), row in snapshots.items():
        if row["revision"] <= row["announced"] or round_num not in events:
            continue
        old_start = row["previous_start"]
        new_start = row["starts"]
        # Initial publication and corrections to long-finished sessions stay quiet.
        if old_start and max(old_start, new_start or old_start) >= (now - timedelta(hours=3)).timestamp() and row["changed"] >= (now - timedelta(hours=24)).timestamp():
            key = f"schedule-change:{season}:{round_num}:{kind}:v{row['revision']}"
            testing_day = events[round_num].get("testing_day")
            path = "/notifications" if testing_day else f"/race-details?season={season}&round={round_num}"
            async with connection() as conn:
                users = await (await conn.execute(
                    """SELECT u.id,u.telegram_id,u.language,u.timezone,u.notification_channel,
                              u.notify_before_mask,u.notify_before, EXISTS(SELECT 1 FROM web_notification_members m WHERE m.user_id=u.id) AS inbox
                       FROM users u WHERE u.archived_at IS NULL AND (COALESCE(u.reminder_sessions,31) & ?) != 0""",
                    (SESSION_BITS[kind],),
                )).fetchall()
            for user in users:
                if not reminder_intervals(user["notify_before_mask"], user["notify_before"]):
                    continue
                en = user["language"] == "en"
                label = SESSION_LABELS[kind][int(en)]
                if testing_day:
                    label = "Pre-season testing" if en else "Предсезонные тесты"
                status = {
                    0: ("new start time", "новое время старта"),
                    1: ("cancelled", "отмена"),
                    2: ("postponed", "перенос"),
                }[row["cancelled"]][int(not en)]
                title = f"{label} · {status}"
                event_name = html.escape(str(events[round_num].get("event_name") or "Grand Prix"))
                if testing_day and not en:
                    event_name = f"День {testing_day}"
                body = f"<b>{title}</b>\n{event_name}"
                if row["cancelled"] == 2:
                    body += "\n" + ("New start time to be confirmed." if en else "Новое время старта уточняется.")
                elif not row["cancelled"] and new_start:
                    with bot_locale(user["language"] or "ru"):
                        local = format_race_time(datetime.fromtimestamp(new_start, timezone.utc).isoformat(), user["timezone"])
                    body += "\n" + html.escape(local)
                channel = user["notification_channel"]
                if user["telegram_id"] and channel in (None, "telegram"):
                    await queued_message(None, user["telegram_id"], body, delivery_key=key,
                                         expires=row["changed"] + 86400, parse_mode="HTML")
                if user["inbox"]:
                    await publish(key, title, body.partition("\n")[2] if testing_day else body, path,
                                  user_id=user["id"], expires=row["changed"] + 86400)
        async with connection() as conn:
            await conn.execute(
                """UPDATE session_reminder_schedule SET announced=? WHERE season=? AND round=? AND kind=? AND revision=?""",
                (row["revision"], season, round_num, kind, row["revision"]),
            )
            await conn.commit()
