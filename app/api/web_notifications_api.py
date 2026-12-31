import json
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from typing import Literal
from app.api.auth_api import require_hybrid_user_id
from app.services.web_notifications import connection, push_config, subscription_key, validate_subscription

router = APIRouter(prefix="/api/web-notifications", tags=["web-notifications"])

Category = Literal['all', 'results', 'predictions', 'voting', 'reminders', 'admin']


def _visible(category: Category) -> str:
    visible = "(event_key NOT LIKE 'admin-error:%' OR EXISTS(SELECT 1 FROM users u WHERE u.id=web_notifications.user_id AND u.role IN ('admin','superadmin') AND u.archived_at IS NULL))"
    category_filter = {'results': "(url LIKE '%-results%' OR event_key LIKE 'weekly-race:%' OR event_key LIKE 'weekly-overtaken:%' OR event_key LIKE 'testing:%')", 'predictions': "url LIKE '/predictions%'", 'voting': "url LIKE '/voting%'", 'reminders': "event_key LIKE 'reminder:%'", 'admin': "event_key LIKE 'admin-error:%'"}.get(category, '1=1')
    visible += f" AND ({category_filter})"
    return visible


@router.get('/unread-count')
async def unread_count(user_id: int = Depends(require_hybrid_user_id)):
    # Homepage inspection must not subscribe users or mark messages as read.
    async with connection() as conn:
        row = await (await conn.execute(f"SELECT COUNT(*) FROM web_notifications WHERE user_id=? AND read_at IS NULL AND {_visible('all')}", (user_id,))).fetchone()
        return {'unread': row[0]}

@router.get("")
async def inbox(before: int = Query(0, ge=0), user_id: int = Depends(require_hybrid_user_id), category: Category = 'all'):
    async with connection() as conn:
        await conn.execute("INSERT OR IGNORE INTO web_notification_members VALUES(?,?)", (user_id,time.time()))
        await conn.commit()
        visible = _visible(category)
        rows = await (await conn.execute(f"SELECT id,title,body,url,created_at,read_at,event_key,e.expires FROM web_notifications LEFT JOIN web_notification_expirations e ON e.notification_id=web_notifications.id WHERE user_id=? AND (?=0 OR id<?) AND {visible} ORDER BY id DESC LIMIT 31", (user_id,before,before))).fetchall()
        unread = await (await conn.execute(f"SELECT COUNT(*) FROM web_notifications WHERE user_id=? AND read_at IS NULL AND {visible}", (user_id,))).fetchone()
        items = [{**{k:r[k] for k in r.keys() if k not in {'event_key', 'expires'}}, "historical_snapshot": '-results' in r['url'] or r['url'].startswith(('/predictions', '/voting')) or r['event_key'].startswith(('weekly-race:', 'weekly-overtaken:')), "priority": r["event_key"].split(":")[1] if r["event_key"].startswith("admin-error:") else None,
                  "reminder": reminder_metadata(r['event_key'], r['expires'])} for r in rows[:30]]
        from app.services.companion import delivery_allowed
        from app.services.reminder_status import RESULT_RECEIPTS, STATUS_KEYS, with_published_finish
        from app.services.session_alerts import closing_key, without_forecast_note
        keys = [row["event_key"].split(":")[1:4] for item, row in zip(items, rows) if item["reminder"]]
        snapshots = {}
        if keys:
            async with conn.execute("""
                WITH requested AS (
                    SELECT CAST(value ->> 0 AS INTEGER) AS season, CAST(value ->> 1 AS INTEGER) AS round, value ->> 2 AS kind
                    FROM json_each(?)
                )
                SELECT r.*, s.starts, s.cancelled, (p.user_id IS NOT NULL AND (r.kind <> 'sprint_quali'
                       OR (p.sprint_pole_driver IS NOT NULL AND p.sprint_winner_driver IS NOT NULL))) AS submitted
                FROM requested r
                LEFT JOIN session_reminder_schedule s USING(season,round,kind)
                LEFT JOIN race_predictions p ON p.user_id=? AND p.season=r.season AND p.round=r.round
            """, (json.dumps(keys), user_id)) as cursor:
                snapshots = {tuple(map(str, r[:3])): r for r in await cursor.fetchall()}
        owner = await (await conn.execute(
            "SELECT id,notification_channel,notification_topics,timezone,language,results_spoiler FROM users WHERE id=?", (user_id,),
        )).fetchone()
        test_days = {}
        for item, row in zip(items, rows):
            key = row["event_key"]
            if key.startswith("testing:"):
                item["testing"] = True
                if owner["results_spoiler"]:
                    # The inbox is also the destination for test days. Keep the podium collapsed.
                    item["body"], _, item["spoiler_body"] = item["body"].partition("\n\n")
                continue
            parts = key.split(":")
            if len(parts) >= 5 and parts[0] in ("schedule-change", "reminder") and parts[2].startswith("-"):
                item["testing"] = True
            if not item["reminder"]:
                continue
            _, season, round_num, kind, *_ = parts
            testing = item.get("testing")
            snapshot = snapshots[(season, round_num, kind)]
            if snapshot and snapshot["cancelled"] is not None and (snapshot["cancelled"] or snapshot["starts"] != row["expires"]):
                from app.services.session_alerts import SESSION_LABELS
                english = owner["language"] == "en"
                label = SESSION_LABELS[kind][int(english)]
                if testing:
                    label = f"Pre-season testing · Day {round_num[1:]}" if english else f"Предсезонные тесты · День {round_num[1:]}"
                if snapshot["cancelled"]:
                    if snapshot["cancelled"] == 2:
                        item["reminder"]["start_utc"] = None
                        item["title"] = f"{label} · " + ("postponed" if english else "перенос")
                        item["body"] = "New start time to be confirmed." if english else "Новое время старта уточняется."
                        item["reminder"]["updated"] = True
                        continue
                    item["reminder"]["cancelled"] = True
                    item["title"] = f"{label} · " + ("cancelled" if english else "отмена")
                    item["body"] = "The session has been cancelled." if english else "Сессия отменена."
                elif snapshot["starts"]:
                    item["reminder"] = reminder_metadata(row["event_key"], snapshot["starts"])
                    try:
                        zone = ZoneInfo(owner["timezone"])
                    except (ValueError, TypeError, ZoneInfoNotFoundError):
                        zone = ZoneInfo("Europe/Moscow")
                    start = datetime.fromtimestamp(snapshot["starts"], zone)
                    item["title"] = f"{label} · " + ("new start time" if english else "новое время старта")
                    item["body"] = f"{start:%d.%m.%Y, %H:%M} · {zone}"
                item["reminder"]["updated"] = True
                if snapshot["cancelled"]:
                    continue
            if testing:
                from app.f1_data import get_testing_schedule_async
                if season not in test_days:
                    test_days[season] = {e["round"]: e for e in await get_testing_schedule_async(int(season))}
                day = test_days[season].get(int(round_num))
                item["reminder"]["kind"] = "testing"
                if day:
                    duration = datetime.fromisoformat(day["race_end_utc"]) - datetime.fromisoformat(day["race_start_utc"])
                    item["reminder"]["duration_minutes"] = int(duration.total_seconds() / 60)
                continue
            if kind in RESULT_RECEIPTS and item["reminder"]["start_utc"]:
                event = {"round": round_num, f"{kind}_start_utc": item["reminder"]["start_utc"]}
                event = await with_published_finish(event, season, datetime.now(timezone.utc), conn=conn)
                if event.get(STATUS_KEYS[kind]) == "results_ready":
                    item["reminder"]["finished"] = True
            body = without_forecast_note(item["body"])
            if body == item["body"]:
                continue
            if row["expires"] and row["expires"] > time.time() and await delivery_allowed(conn, owner, closing_key(season, round_num, kind), "inbox", submitted=snapshot["submitted"]):
                item["prediction_url"] = "/predictions?tab=form"
            else:
                item["body"] = body
        return {"items":items, "next_before":rows[29]["id"] if len(rows)>30 else None, "unread":unread[0], "push":{**push_config(), "channel":owner["notification_channel"]}}


def reminder_metadata(event_key, expires):
    # The stored push expiration is the scheduled UTC start, not created_at +
    # lead time (delivery can be delayed). Never infer a start from message text.
    if not event_key.startswith('reminder:'):
        return None
    from app.services.reminder_status import SESSION_MINUTES
    parts = event_key.split(':')
    kind = parts[3] if len(parts) >= 5 else ''
    if kind not in SESSION_MINUTES:
        return None
    try:
        start = datetime.fromtimestamp(float(expires), timezone.utc).isoformat() if expires is not None else None
    except (ValueError, TypeError, OverflowError, OSError):
        start = None
    return {'kind': kind, 'start_utc': start, 'duration_minutes': SESSION_MINUTES[kind]}

class ReadBody(BaseModel):
    category: Category = 'all'
    through_id: int = Field(ge=1)

@router.post("/read")
async def mark_read(body: ReadBody, user_id: int = Depends(require_hybrid_user_id)):
    async with connection() as conn:
        await conn.execute(f"UPDATE web_notifications SET read_at=? WHERE user_id=? AND id<=? AND read_at IS NULL AND {_visible(body.category)}", (time.time(),user_id,body.through_id))
        await conn.commit()
    return {"ok":True}

class SubscriptionBody(BaseModel):
    endpoint: str = Field(max_length=2048)
    p256dh: str = Field(max_length=128)
    auth: str = Field(max_length=32)
    application_server_key: str | None = Field(default=None, max_length=128)
    switch_to_web: bool = Field(default=False, strict=True)

@router.post("/subscription")
async def subscribe(body: SubscriptionBody, user_id: int = Depends(require_hybrid_user_id)):
    config = push_config()
    if not config["enabled"]:
        raise HTTPException(503, "Push ещё не настроен на сервере")
    subscription = {"endpoint":body.endpoint,"keys":{"p256dh":body.p256dh,"auth":body.auth}}
    if body.application_server_key is not None:
        if body.application_server_key.rstrip("=") != config["public_key"]:
            raise HTTPException(409, "Ключ push изменился. Обновите страницу и подключите push заново.")
        subscription["application_server_key"] = config["public_key"]
    try:
        validate_subscription(subscription)
    except (ValueError, TypeError):
        raise HTTPException(400, "Некорректная push-подписка")
    async with connection() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        existing = await (await conn.execute("SELECT user_id FROM web_push_subscriptions WHERE endpoint=?", (body.endpoint,))).fetchone()
        if existing and existing[0] != user_id:
            raise HTTPException(409, "Эта подписка принадлежит другому аккаунту. Отключите её в браузере и подключите заново.")
        count = await (await conn.execute("SELECT COUNT(*) FROM web_push_subscriptions WHERE user_id=?", (user_id,))).fetchone()
        if not existing and count[0]>=10:
            raise HTTPException(400, "Достигнут лимит устройств")
        await conn.execute("INSERT OR IGNORE INTO web_notification_members VALUES(?,?)", (user_id,time.time()))
        await conn.execute("INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at) VALUES(?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET subscription=excluded.subscription", (user_id,body.endpoint,json.dumps(subscription),time.time()))
        if body.switch_to_web:
            await conn.execute("UPDATE users SET notification_channel='web' WHERE id=?", (user_id,))
        await conn.commit()
    return {"ok":True}

class EndpointBody(BaseModel):
    endpoint: str = Field(max_length=2048)
    application_server_key: str | None = Field(default=None, max_length=128)

@router.post("/subscription/status")
async def subscription_status(body: EndpointBody, user_id: int = Depends(require_hybrid_user_id)):
    async with connection() as conn:
        row = await (await conn.execute(
            "SELECT id,user_id,created_at,subscription FROM web_push_subscriptions WHERE user_id=? AND endpoint=?",
            (user_id, body.endpoint),
        )).fetchone()
        if not row:
            return {"subscribed": False}
        # Only consult receipts for this exact registration, never a reused device ID.
        receipt = await (await conn.execute(
            """SELECT error FROM telegram_deliveries WHERE telegram_id=? AND event_key LIKE ?
               AND status IN ('sent','failed','blocked') ORDER BY updated DESC LIMIT 1""",
            (row["id"], f"webpush:%:{row['id']}:{subscription_key(row)}"),
        )).fetchone()
    error = (receipt[0] or "") if receipt else ""
    public = push_config()["public_key"]
    registered = json.loads(row["subscription"]).get("application_server_key")
    keys = (body.application_server_key, registered)
    if "VapidPkHashMismatch" in error or (public and any(key and key.rstrip("=") != public for key in keys)):
        return {"subscribed": True, "needs_refresh": True}
    if "HTTP 401" in error or "HTTP 403" in error:
        return {"subscribed": True, "delivery_error": True}
    return {"subscribed": True}


@router.delete("/subscription")
async def unsubscribe(body: EndpointBody, user_id: int = Depends(require_hybrid_user_id)):
    async with connection() as conn:
        await conn.execute("DELETE FROM web_push_subscriptions WHERE user_id=? AND endpoint=?", (user_id,body.endpoint))
        await conn.commit()
    return {"ok":True}
