"""Preferences shared by Telegram, the website and queued deliveries."""
from time import time

from app.db import db

TOPICS = (
    (1, "Итоги гонки", "Race results"),
    (16, "Итоги других сессий", "Other session results"),
    (2, "Прогнозы", "Predictions"),
    (4, "Голосования", "Voting"),
    (8, "Игры и заезды", "Games and races"),
)
INTERESTS = {
    "weekend": ("/season", "Расписание и результаты", "Schedule and results"),
    "predictions": ("/predictions", "Прогнозы и лиги", "Predictions and leagues"),
    "guide": ("/wiki", "Правила и термины", "Rules and terminology"),
}
CHANNELS = (
    ("telegram", "В Telegram", "In Telegram"),
    ("web", "Push на устройстве", "Device push"),
    ("inbox", "Только история на сайте", "Website inbox only"),
)


async def preferences(user_id):
    if not db.conn:
        await db.connect()
    async with db.conn.execute(
        "SELECT companion_interest, notification_channel, notification_topics, reminder_sessions, "
        "notifications_enabled, telegram_id FROM users WHERE id=? AND archived_at IS NULL", (user_id,),
    ) as cursor:
        row = await cursor.fetchone()
    return dict(row) if row else None


async def join_web_inbox(conn, user_id):
    """Start receiving new events without resetting an existing membership."""
    await conn.execute(
        "INSERT OR IGNORE INTO web_notification_members(user_id,joined_at) "
        "SELECT id,? FROM users WHERE id=? AND archived_at IS NULL",
        (time(), user_id),
    )


async def save(user_id, *, interest=None, channel=None, topics=None, sessions=None, sound=None):
    async with db.transaction() as conn:
        await conn.execute(
            """UPDATE users SET companion_interest=COALESCE(?,companion_interest),
               notification_channel=COALESCE(?,notification_channel),
               notification_topics=COALESCE(?,notification_topics),
               reminder_sessions=COALESCE(?,reminder_sessions),
               notifications_enabled=COALESCE(?,notifications_enabled),
               updated_at=CURRENT_TIMESTAMP WHERE id=? AND archived_at IS NULL""",
            (interest, channel, topics, sessions, sound, user_id),
        )
        if channel in ("web", "inbox") or interest not in (None, "skipped"):
            await join_web_inbox(conn, user_id)


def topic_for(key):
    if key.startswith("season-summary:"):
        # The annual community post covers race results, predictions, voting and games.
        return 1 | 2 | 4 | 8
    if key.startswith(("prediction:", "prediction-")):
        return 2
    if key.startswith("voting-"):
        return 4
    if key.startswith("weekly-"):
        return 8
    route = key.rsplit(":", 1)[-1]
    if key.startswith(("race-photo:", "race-recap")) or route == "race-results":
        return 1
    if key.startswith(("classification:", "testing:")) or route in {
        "quali-results", "sprint-quali-results", "sprint-results",
    }:
        return 16
    return 0


async def delivery_allowed(conn, user, key, channel, *, submitted=None):
    if key.startswith("race-recap-text:"):
        return False
    topic = topic_for(key)
    if topic or key.startswith(("reminder:", "schedule-change:")):
        if channel != "inbox" and user["notification_channel"] not in (None, channel):
            return False
        if topic and not user["notification_topics"] & topic:
            return False
    parts = key.split(":")
    if parts[0] == "schedule-change" and len(parts) >= 5:
        from app.session_reminders import reminder_intervals, session_enabled
        if not session_enabled(user["reminder_sessions"], parts[3]) or not reminder_intervals(user["notify_before_mask"], user["notify_before"]):
            return False
    if parts[0] == "voting-invite":
        if len(parts) != 3:
            return False  # Never revive obsolete per-chat invitations.
        if submitted is None:
            async with conn.execute(
                """SELECT 1 FROM race_votes WHERE user_id=?1 AND season=?2 AND round=?3
                   UNION ALL SELECT 1 FROM driver_votes WHERE user_id=?1 AND season=?2 AND round=?3 LIMIT 1""",
                (user["id"], *parts[1:]),
            ) as cursor:
                submitted = await cursor.fetchone() is not None
        return not submitted
    is_opening = channel != "inbox" and key.startswith(("prediction:open:", "prediction-open:"))
    is_closing = parts[:2] == ["prediction", "closing"] or parts[0] == "prediction-closing"
    is_result = (
        parts[:2] in (["prediction", "results"], ["prediction", "results-updated"], ["prediction", "results-manual"])
        or parts[0] in {"prediction-results", "prediction-results-updated"}
    )
    if is_opening or is_closing or is_result:
        offset = 2 if parts[0] == "prediction" else 1
        if len(parts) > offset + 1:
            if submitted is None:
                sprint = is_closing and parts[offset + 2:offset + 3] == ["sprint"]
                async with conn.execute(
                    "SELECT 1 FROM race_predictions WHERE user_id=? AND season=? AND round=?"
                    + (" AND sprint_pole_driver IS NOT NULL AND sprint_winner_driver IS NOT NULL" if sprint else ""),
                    (user["id"], *parts[offset:offset + 2]),
                ) as cursor:
                    submitted = await cursor.fetchone() is not None
            if ((is_opening or is_closing) and submitted) or (is_result and not submitted):
                return False
    return True
