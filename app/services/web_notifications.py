"""Website inbox and a durable, bounded Web Push outbox. No Telegram dependency."""
import base64
import hashlib
import html
import json
import logging
from collections import defaultdict
import os
import re
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import aiosqlite
from app.db import db
from app.team_identity import favorite_team_name

logger = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS web_notification_members (
 user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 joined_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS web_notifications (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 event_key TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, url TEXT NOT NULL,
 created_at REAL NOT NULL, read_at REAL, UNIQUE(user_id,event_key)
);
CREATE INDEX IF NOT EXISTS web_notifications_user ON web_notifications(user_id,id DESC);
CREATE TABLE IF NOT EXISTS web_notification_events (event_key TEXT PRIMARY KEY, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS web_push_subscriptions (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 endpoint TEXT NOT NULL UNIQUE, subscription TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS web_push_outbox (
 notification_id INTEGER REFERENCES web_notifications(id) ON DELETE CASCADE,
 subscription_id INTEGER REFERENCES web_push_subscriptions(id) ON DELETE CASCADE,
 attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL, done INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(notification_id,subscription_id)
);
CREATE INDEX IF NOT EXISTS web_push_pending ON web_push_outbox(done,next_attempt);
CREATE TABLE IF NOT EXISTS web_notification_expirations (
 notification_id INTEGER PRIMARY KEY REFERENCES web_notifications(id) ON DELETE CASCADE,
 expires REAL NOT NULL
);
"""

@asynccontextmanager
async def connection():
    async with aiosqlite.connect(db.db_path) as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.execute("PRAGMA busy_timeout=10000")
        yield conn

async def initialize(conn):
    await conn.executescript(SCHEMA)
    from app.services.notification_clicks import SCHEMA as notification_clicks_schema
    from app.services.schedule_changes import SCHEMA as session_schedule_schema
    await conn.executescript(notification_clicks_schema + session_schedule_schema)

def push_config():
    public = os.getenv("WEB_PUSH_PUBLIC_KEY", "")
    return {"enabled": bool(public and os.getenv("WEB_PUSH_PRIVATE_KEY") and os.getenv("WEB_PUSH_SUBJECT")), "public_key": public}

def validate_subscription(data: dict) -> None:
    # Explicit vendor allowlist prevents subscriptions from becoming an SSRF proxy.
    url = urlsplit(data.get("endpoint", ""))
    host = url.hostname or ""
    allowed = host in {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"} or host.endswith(".notify.windows.com")
    if url.scheme != "https" or not allowed or url.port not in (None, 443) or url.username or url.password or url.fragment:
        raise ValueError("Неподдерживаемый адрес push-сервиса")
    for key, size in (("p256dh", 65), ("auth", 16)):
        value = data.get("keys", {}).get(key, "")
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value):
            raise ValueError("Некорректный ключ подписки")
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        if len(raw) != size or (key == "p256dh" and raw[0] != 4):
            raise ValueError("Некорректный ключ подписки")

async def has_members():
    async with connection() as conn:
        try:
            row = await (await conn.execute("SELECT 1 FROM web_notification_members LIMIT 1")).fetchone()
            return bool(row)
        except aiosqlite.OperationalError:
            return False

async def publish(event_key: str, title: str, body: str, url: str, *, user_id=None, rows=None, expires=None, forecast=False, merge_session=None):
    """Called only by live event triggers; existing startup watermarks stay authoritative."""
    if not await has_members():
        return
    now = time.time()
    text = html.unescape(re.sub(r"<[^>]*>", "", body))
    if not url.startswith("/") or url.startswith("//"):
        raise ValueError("Notification URL must be local")
    async with connection() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        await conn.execute("INSERT OR IGNORE INTO web_notification_events VALUES(?,?)", (event_key,now))
        event_time = (await (await conn.execute("SELECT created_at FROM web_notification_events WHERE event_key=?", (event_key,))).fetchone())[0]
        from app.services.notification_clicks import tracked_url
        from app.services.companion import delivery_allowed
        members = await (await conn.execute(
            "SELECT u.id,u.notification_channel,u.notification_topics,u.results_spoiler,u.language,u.reminder_sessions,u.notify_before,u.notify_before_mask,u.timezone FROM web_notification_members m JOIN users u ON u.id=m.user_id WHERE u.archived_at IS NULL AND m.joined_at<=?"
            + (" AND m.user_id=?" if user_id is not None else ""), (event_time,user_id) if user_id is not None else (event_time,),
        )).fetchall()
        drivers_by_user, teams_by_user = defaultdict(set), defaultdict(set)
        if rows:
            targets = json.dumps([m["id"] for m in members if not m["results_spoiler"]])
            async with conn.execute("""SELECT f.user_id, f.driver_code FROM json_each(?) j
                                       JOIN favorite_drivers f ON f.user_id=j.value""", (targets,)) as cursor:
                async for uid, code in cursor:
                    drivers_by_user[uid].add(code.upper())
            async with conn.execute("""SELECT f.user_id, f.constructor_name FROM json_each(?) j
                                       JOIN favorite_teams f ON f.user_id=j.value""", (targets,)) as cursor:
                async for uid, team in cursor:
                    teams_by_user[uid].add(favorite_team_name(team).lower())
        submitted = None
        parts = event_key.replace("prediction:", "prediction-", 1).split(":")
        if user_id is None and len(parts) >= 3 and (parts[0].startswith(("prediction-closing", "prediction-results")) or (parts[0] == "reminder" and forecast)):
            async with conn.execute("SELECT user_id FROM race_predictions WHERE season=? AND round=?",
                                    parts[1:3]) as cursor:
                submitted = {r[0] for r in await cursor.fetchall()}
        destinations = {}
        for member in members:
            uid = member["id"]
            predicted = uid in submitted if submitted is not None else None
            if not await delivery_allowed(conn, member, event_key, "inbox", submitted=predicted):
                continue
            hidden = bool(rows and member["results_spoiler"])
            personalized = ("Open the results when you’re ready." if member["language"] == "en" else "Откройте результаты, когда будете готовы.") if hidden else text
            if rows and not hidden:
                drivers, teams = drivers_by_user[uid], teams_by_user[uid]
                favorites = [r for r in rows if str(r.get("code", "")).upper() in drivers or favorite_team_name(str(r.get("team", ""))).lower() in teams]
                if favorites:
                    personalized += "\n\n⭐ Ваше избранное\n" + "\n".join(f"P{r.get('position', '—')} · {r.get('name', '')} · {r.get('team', '')}" for r in favorites)
            destination, item_key, item_title, item_expires = url, event_key, title, expires
            if merge_session:
                from app.services.session_alerts import subscribed_to_deadline
                from app.utils.notifications import get_notification_text
                event, kind, minutes, session_key = merge_session
                if subscribed_to_deadline(member, event['season'], event['round'], kind, minutes):
                    item_key = session_key
                    destination = f"/race-details?season={event['season']}&round={event['round']}"
                    item_title = "Session starting soon" if member["language"] == "en" else "Скоро сессия"
                    reminder = get_notification_text(event, member["timezone"], minutes,
                                                     event_kind=kind, language=member["language"] or "ru")
                    personalized = html.unescape(re.sub(r"<[^>]*>", "", reminder))
                    await conn.execute("INSERT OR IGNORE INTO web_notification_events VALUES(?,?)", (item_key, now))
            if item_key.startswith("reminder:") and (forecast or merge_session):
                from app.services.session_alerts import forecast_note
                _, season, round_num, *_ = item_key.split(":")
                if await delivery_allowed(conn, member, f"prediction-closing:{season}:{round_num}", "inbox", submitted=predicted):
                    personalized += "\n\n" + forecast_note(member["language"])
            key = (item_key, destination)
            if key not in destinations:
                destinations[key] = await tracked_url(conn, item_key, destination, 'web')
            tracked_destination = destinations[key]
            cursor = await conn.execute("INSERT OR IGNORE INTO web_notifications(user_id,event_key,title,body,url,created_at) VALUES(?,?,?,?,?,?)",
                                        (uid,item_key,item_title,personalized,tracked_destination,now))
            if cursor.rowcount:
                if item_expires is not None:
                    await conn.execute('INSERT INTO web_notification_expirations VALUES(?,?)', (cursor.lastrowid, item_expires))
                await conn.execute("INSERT OR IGNORE INTO web_push_outbox(notification_id,subscription_id,next_attempt) SELECT ?,id,? FROM web_push_subscriptions WHERE user_id=?", (cursor.lastrowid,now,uid))
        await conn.commit()



def subscription_key(row):
    # A rowid can be reused after unsubscribe. Bind queued work to this registration.
    identity = f"{row['user_id']}:{row['created_at']}:{row['subscription']}"
    return hashlib.sha256(identity.encode()).hexdigest()


async def dispatch_push(*, not_before: float):
    """Bridge existing transactional producers into the common delivery engine."""
    from app.services.telegram_outbox import enqueue, drain
    async with connection() as conn:
        jobs = await (await conn.execute('''SELECT o.notification_id,o.subscription_id,o.attempts,n.title,n.body,n.url,n.event_key,n.created_at AS published,e.expires,s.user_id,s.created_at,s.subscription
            FROM web_push_outbox o JOIN web_notifications n ON n.id=o.notification_id
            JOIN web_push_subscriptions s ON s.id=o.subscription_id AND s.user_id=n.user_id
            LEFT JOIN web_notification_expirations e ON e.notification_id=n.id
            WHERE o.done=0 ORDER BY n.id LIMIT 100''')).fetchall()
    for job in jobs:
        # Existing queued work survives restart, but not its original TTL.
        key = subscription_key(job)
        payload = {'subscription_key': key, 'event_key':job['event_key'], 'session_expires':job['expires'], 'data':{'title':job['title'],'body':job['body'][:600],
                    'url':job['url'],'tag':f"notification-{job['notification_id']}"}}
        await enqueue(f"webpush:{job['notification_id']}:{job['subscription_id']}:{key}", '', None,
                      [(job['subscription_id'],'UTC')],min(job['expires'] or job['published']+3600,job['published']+3600),channel='webpush',payload=payload,
                      initial_status='unknown' if job['attempts'] else 'pending')
        async with connection() as conn:
            await conn.execute('UPDATE web_push_outbox SET done=1 WHERE notification_id=? AND subscription_id=? AND EXISTS (SELECT 1 FROM web_push_subscriptions s WHERE s.id=subscription_id AND s.user_id=? AND s.created_at=?)', (job['notification_id'],job['subscription_id'],job['user_id'],job['created_at']))
            await conn.commit()
    await drain(limit=30)


async def publish_safely(*args, **kwargs):
    try:
        await publish(*args, **kwargs)
    except Exception:
        logger.exception("Website notification persistence failed")

async def classification(season, round_num, title, route, rows):
    def display(row):
        value = row.get('display', row.get('points'))
        return '—' if value is None or str(value).strip().lower() in ('', 'none', 'nan') or row.get('data_complete') is False else str(value)
    body = "\n".join(f"P{r.get('position', '—')} · {r.get('name', '')} · {r.get('team', '')} · {display(r)}" for r in rows)
    await publish_safely(f"{season}:{round_num}:{route}", title, body, f"/{route}?season={season}&round={round_num}&mode=archive", rows=rows)

async def poll_web_notifications(*, not_before: float):
    """Web-only accounts get the same upcoming-session reminder text and preferences."""
    from datetime import datetime, timezone
    from app.f1_data import get_season_schedule_short_async
    from app.utils.notifications import get_notification_text
    from app.services.schedule_changes import observe, reminder_key
    from app.services.reminder_status import session_phase
    from app.services.session_alerts import forecast_kind
    if not await has_members():
        return
    # Existing deliveries must not depend on the schedule provider being online.
    await dispatch_push(not_before=not_before)
    now = time.time()
    season = datetime.now(timezone.utc).year
    schedule = await get_season_schedule_short_async(season) or []
    from app.session_reminders import SESSION_BITS, session_enabled, reminder_intervals
    snapshots = await observe(season, schedule, datetime.fromtimestamp(now, timezone.utc))
    async with connection() as conn:
        members = await (await conn.execute("SELECT u.id,u.timezone,u.notify_before,u.notify_before_mask,u.reminder_sessions,u.language,m.joined_at FROM web_notification_members m JOIN users u ON u.id=m.user_id WHERE u.archived_at IS NULL")).fetchall()
    intervals = [(user, reminder_intervals(user["notify_before_mask"], user["notify_before"])) for user in members]
    leads = {minutes for _, values in intervals for minutes in values}
    for event in schedule:
        if event.get("is_cancelled") or not event.get("round"):
            continue
        for kind in SESSION_BITS:
            if event.get("is_testing") and kind != "race":
                continue
            if session_phase(event, kind, datetime.fromtimestamp(now, timezone.utc))[0] != "before":
                continue
            value = event.get(f"{kind}_start_utc")
            if not value:
                continue
            try:
                start = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if start.tzinfo is None:
                    start = start.replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                continue
            due_leads = {lead for lead in leads if 0 <= now - (start.timestamp() - lead * 60) <= 90}
            if not due_leads:
                continue
            display_event = None
            for user, values in intervals:
                if not session_enabled(user["reminder_sessions"], kind):
                    continue
                for minutes in values:
                    if minutes not in due_leads:
                        continue
                    due = start.timestamp() - minutes * 60
                    if due < max(not_before,user["joined_at"]):
                        continue
                    if display_event is None and kind in {'race', 'sprint'}:
                        from app.services.championship import enrich_event
                        display_event = await enrich_event(event, season, phase='race' if kind == 'race' else 'weekend', schedule=schedule)
                    language = user["language"] or "ru"
                    text = get_notification_text(display_event or event,user["timezone"] or "Europe/Moscow",(start.timestamp()-now)/60,event_kind=kind,language=language)
                    key = reminder_key(season, event["round"], kind, minutes, snapshots.get((event["round"], kind)))
                    await publish_safely(key, "Session starting soon" if language == "en" else "Скоро сессия", text,
                        f"/race-details?season={season}&round={event['round']}", user_id=user["id"], expires=start.timestamp(), forecast=forecast_kind(event, start, kind, minutes))
