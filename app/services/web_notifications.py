"""Website inbox and a durable, bounded Web Push outbox. No Telegram dependency."""
import base64
import hashlib
import html
import json
import logging
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
import os
import re
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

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
    async with db.session(timeout=10) as conn:
        yield conn

async def initialize(conn):
    if getattr(conn, "postgres", False):
        return
    await conn.executescript(SCHEMA)
    from app.services.notification_clicks import SCHEMA as notification_clicks_schema
    from app.services.schedule_changes import SCHEMA as session_schedule_schema
    await conn.executescript(notification_clicks_schema + session_schedule_schema)

@lru_cache(maxsize=2)
def _load_signer(path: Path, version: tuple, configured_public: str):
    """Cache by file identity so a mounted PEM can rotate without a restart."""
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    try:
        private = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(private, ec.EllipticCurvePrivateKey) or not isinstance(private.curve, ec.SECP256R1):
            raise ValueError("Expected P-256")
    except (ValueError, TypeError, UnsupportedAlgorithm):
        logger.error("Web Push disabled: invalid VAPID signing key")
        return None
    raw = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    public = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    if configured_public.rstrip("=") != public:
        logger.warning("WEB_PUSH_PUBLIC_KEY differs from signer; using the signing key's public key")
    return private, public


def push_credentials():
    path = os.getenv("WEB_PUSH_PRIVATE_KEY")
    public = os.getenv("WEB_PUSH_PUBLIC_KEY", "").strip()
    subject = os.getenv("WEB_PUSH_SUBJECT", "").strip()
    if not path or not public or not re.fullmatch(r"mailto:[^@\s]+@[^@\s]+|https://[^/\s]+(?:/[^\s]*)?", subject):
        return None
    try:
        pem = Path(path)
        stat = pem.stat()
        keys = _load_signer(pem, (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns), public)
    except OSError:
        logger.error("Web Push disabled: VAPID signing key is unreadable")
        return None
    return (*keys, subject) if keys else None


def push_config():
    credentials = push_credentials()
    return {"enabled": bool(credentials), "public_key": credentials[1] if credentials else ""}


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
        # A failed lookup must reach publish_safely, not acknowledge an empty audience.
        row = await (await conn.execute("SELECT 1 FROM web_notification_members LIMIT 1")).fetchone()
        return bool(row)

async def publish(event_key: str, title: str, body: str, url: str, *, user_id=None, rows=None, expires=None, forecast=False, merge_session=None, english=None, published_at=None):
    """Called only by live event triggers; existing startup watermarks stay authoritative."""
    if not await has_members():
        return
    now = time.time() if published_at is None else published_at
    text = html.unescape(re.sub(r"<[^>]*>", "", body))
    if english:
        english_title, english_body = english
        english_text = html.unescape(re.sub(r"<[^>]*>", "", english_body))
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
        if user_id is None and len(parts) >= 3 and (parts[0].startswith(("prediction-open", "prediction-closing", "prediction-results")) or (parts[0] == "reminder" and forecast)):
            sprint = parts[3:4] in (["sprint_quali"], ["sprint"])
            async with conn.execute("SELECT user_id FROM race_predictions WHERE season=? AND round=?"
                                    + (" AND sprint_pole_driver IS NOT NULL AND sprint_winner_driver IS NOT NULL" if sprint else ""),
                                    parts[1:3]) as cursor:
                submitted = {r[0] for r in await cursor.fetchall()}
        if user_id is None and parts[0] == "voting-invite" and len(parts) == 3:
            async with conn.execute(
                """SELECT user_id FROM race_votes WHERE season=?1 AND round=?2
                   UNION SELECT user_id FROM driver_votes WHERE season=?1 AND round=?2""", parts[1:],
            ) as cursor:
                submitted = {r[0] for r in await cursor.fetchall()}
        destinations = {}
        for member in members:
            uid = member["id"]
            predicted = uid in submitted if submitted is not None else None
            if not await delivery_allowed(conn, member, event_key, "inbox", submitted=predicted):
                continue
            is_english = member["language"] == "en"
            destination, item_key, item_expires = url, event_key, expires
            item_title, personalized = (english_title, english_text) if english and is_english else (title, text)
            if rows and member["results_spoiler"]:
                personalized = "Open the results when you’re ready." if is_english else "Откройте результаты, когда будете готовы."
            elif rows:
                drivers, teams = drivers_by_user[uid], teams_by_user[uid]
                favorites = [r for r in rows if str(r.get("code", "")).upper() in drivers or favorite_team_name(str(r.get("team", ""))).lower() in teams]
                if favorites:
                    heading = "Your favorites" if is_english else "Ваше избранное"
                    personalized += f"\n\n⭐ {heading}\n" + "\n".join(f"P{r.get('position', '—')} · {r.get('name', '')} · {r.get('team', '')}" for r in favorites)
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
                from app.services.session_alerts import closing_key, forecast_note
                _, season, round_num, kind, *_ = item_key.split(":")
                if await delivery_allowed(conn, member, closing_key(season, round_num, kind), "inbox", submitted=predicted):
                    personalized += "\n\n" + forecast_note(member["language"], kind)
            key = (item_key, destination)
            if key not in destinations:
                destinations[key] = await tracked_url(conn, item_key, destination, 'web')
            tracked_destination = destinations[key]
            cursor = await conn.execute("INSERT OR IGNORE INTO web_notifications(user_id,event_key,title,body,url,created_at) VALUES(?,?,?,?,?,?)",
                                        (uid,item_key,item_title,personalized,tracked_destination,now))
            if cursor.rowcount:
                if item_expires is not None:
                    await conn.execute('INSERT INTO web_notification_expirations VALUES(?,?)', (cursor.lastrowid, item_expires))
                if await delivery_allowed(conn, member, item_key, "web", submitted=predicted):
                    await conn.execute("INSERT OR IGNORE INTO web_push_outbox(notification_id,subscription_id,next_attempt) SELECT ?,id,? FROM web_push_subscriptions WHERE user_id=?", (cursor.lastrowid,now,uid))
        await conn.commit()



def subscription_key(row):
    # A rowid can be reused after unsubscribe. Bind queued work to this registration.
    identity = f"{row['user_id']}:{row['created_at']}:{row['subscription']}"
    return hashlib.sha256(identity.encode()).hexdigest()


async def queue_device_push(job, *, transaction=None):
    """Freeze a single registration and its message in the common delivery queue."""
    from app.services.telegram_outbox import enqueue

    key = subscription_key(job)
    payload = {
        'subscription_key': key, 'event_key': job['event_key'], 'session_expires': job['expires'],
        'data': {'title': job['title'], 'body': job['body'][:600], 'url': job['url'],
                 'tag': f"notification-{job['notification_id']}"},
    }
    ttl_end = job['published'] + 3600
    await enqueue(
        f"webpush:{job['notification_id']}:{job['subscription_id']}:{key}", '', None,
        [(job['subscription_id'], 'UTC')], min(job['expires'] or ttl_end, ttl_end),
        channel='webpush', payload=payload, initial_status='unknown' if job['attempts'] else 'pending',
        transaction=transaction,
    )


async def dispatch_push(*, not_before: float):
    """Bridge existing transactional producers into the common delivery engine."""
    from app.services.telegram_outbox import drain
    async with connection() as conn:
        jobs = await (await conn.execute('''SELECT o.notification_id,o.subscription_id,o.attempts,n.title,n.body,n.url,n.event_key,n.created_at AS published,e.expires,s.user_id,s.created_at,s.subscription
            FROM web_push_outbox o JOIN web_notifications n ON n.id=o.notification_id
            JOIN web_push_subscriptions s ON s.id=o.subscription_id AND s.user_id=n.user_id
            LEFT JOIN web_notification_expirations e ON e.notification_id=n.id
            WHERE o.done=0 ORDER BY n.id LIMIT 100''')).fetchall()
    for job in jobs:
        # Existing queued work survives restart, but not its original TTL.
        await queue_device_push(job)
        async with connection() as conn:
            await conn.execute('UPDATE web_push_outbox SET done=1 WHERE notification_id=? AND subscription_id=? AND EXISTS (SELECT 1 FROM web_push_subscriptions s WHERE s.id=subscription_id AND s.user_id=? AND s.created_at=?)', (job['notification_id'],job['subscription_id'],job['user_id'],job['created_at']))
            await conn.commit()
    await drain(limit=30)


async def publish_safely(*args, **kwargs) -> bool:
    try:
        await publish(*args, **kwargs)
        return True
    except Exception:
        logger.exception("Website notification persistence failed")
        return False

async def classification(season, round_num, title, route, rows, *, english_title=None, published_at=None) -> bool:
    def display(row):
        value = row.get('display', row.get('points'))
        return '—' if value is None or str(value).strip().lower() in ('', 'none', 'nan') or row.get('data_complete') is False else str(value)
    body = "\n".join(f"P{r.get('position', '—')} · {r.get('name', '')} · {r.get('team', '')} · {display(r)}" for r in rows)
    return await publish_safely(f"{season}:{round_num}:{route}", title, body,
                                f"/{route}?season={season}&round={round_num}&mode=archive",
                                rows=rows, english=(english_title, body) if english_title else None,
                                published_at=published_at)

async def poll_web_notifications(*, not_before: float):
    """Web-only accounts get the same upcoming-session reminder text and preferences."""
    from datetime import datetime, timezone
    from app.f1_data import get_season_schedule_short_async, get_testing_schedule_async
    from app.utils.notifications import get_notification_text
    from app.services.schedule_changes import observe, reminder_key
    from app.services.reminder_status import session_phase
    from app.services.session_alerts import forecast_kind
    if not await has_members():
        return
    now = time.time()
    season = datetime.now(timezone.utc).year
    try:
        schedule = await get_season_schedule_short_async(season) or []
        schedule = schedule + await get_testing_schedule_async(season)
        snapshots = await observe(season, schedule, datetime.fromtimestamp(now, timezone.utc))
    finally:
        # Check pending alerts against this poll's revisions. An offline calendar
        # must still allow delivery using the last persisted schedule.
        await dispatch_push(not_before=not_before)
    from app.session_reminders import SESSION_BITS, session_enabled, reminder_intervals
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
                    if due < user["joined_at"]:
                        continue
                    if display_event is None and kind in {'race', 'sprint'} and not event.get("is_testing"):
                        from app.services.championship import enrich_event
                        display_event = await enrich_event(event, season, phase='race' if kind == 'race' else 'weekend', schedule=schedule)
                    language = user["language"] or "ru"
                    # The inbox renders the test day in its title and maintains a live countdown.
                    text = get_notification_text(display_event or event, user["timezone"] or "Europe/Moscow",
                                                 (start.timestamp()-now)/60, event_kind=kind, language=language,
                                                 details_only=bool(event.get("testing_day")))
                    key = reminder_key(season, event["round"], kind, minutes, snapshots.get((event["round"], kind)))
                    title = "Session starting soon" if language == "en" else "Скоро сессия"
                    url = f"/race-details?season={season}&round={event['round']}"
                    if event.get("is_testing"):
                        title = "Pre-season testing" if language == "en" else "Предсезонные тесты"
                        url = "/notifications"
                        if day := event.get("testing_day"):
                            title += f" · Day {day}" if language == "en" else f" · День {day}"
                    await publish_safely(key, title, text, url, user_id=user["id"], expires=start.timestamp(),
                                         forecast=forecast_kind(event, start, kind, minutes))
