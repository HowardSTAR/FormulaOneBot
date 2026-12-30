"""One ticket command path for the website, Telegram WebApp and private bot chats."""

import io
import os
import time

from fastapi import HTTPException
from PIL import Image, ImageOps

from app.admin_config import get_primary_admin_telegram_id
from app.db import db
from app.services.hub import audit, enabled, one

CATEGORIES = {
    "bug": "Ошибка в приложении",
    "data": "Данные Формулы-1",
    "predictions": "Прогнозы",
    "coins": "TT Coins",
    "shop": "Магазин",
    "account": "Аккаунт",
    "idea": "Предложение",
    "other": "Другое",
}
STATES = {
    "new": "Новое",
    "working": "В работе",
    "user": "Ждём пользователя",
    "staff": "Ждём поддержки",
    "closed": "Закрыто",
}
MAX_SIZE = 1_400_000
PAGE = 8


def attachment(raw, staff=False):
    if not raw:
        return None
    if len(raw) > MAX_SIZE:
        raise HTTPException(413, "File too large")
    if staff and raw.startswith(b"TXT\0"):
        try:
            return b"TXT\0" + raw[4:].decode().encode()
        except UnicodeError:
            raise HTTPException(422, "Invalid text")
    try:
        with Image.open(io.BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as source:
            if source.width * source.height > 12000000:
                raise ValueError()
            source.thumbnail((1600, 1600))
            out = io.BytesIO()
            ImageOps.exif_transpose(source).convert("RGB").save(out, "JPEG", quality=84)
            if out.tell() > MAX_SIZE:
                raise ValueError()
            return out.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(422, "Invalid image")


def is_staff(row):
    moderators = os.getenv("TT_MODERATOR_IDS", "").replace(" ", "").split(",")
    return (
        row["role"] in ("admin", "superadmin")
        or str(row["id"]) in moderators
        or (row["telegram_id"] and row["telegram_id"] == get_primary_admin_telegram_id())
        or False
    )


async def identity(conn, uid, staff=False):
    if not enabled("tickets"):
        raise HTTPException(404)
    row = await one(
        conn, "SELECT id,role,telegram_id,language FROM users WHERE id=? AND archived_at IS NULL", (uid,)
    )
    if not row or staff and not is_staff(row):
        raise HTTPException(403)
    return row


async def moderators(conn):
    rows = await conn.execute_fetchall(
        """SELECT id,role,telegram_id,coalesce(display_name,telegram_username,'#'||id) name
        FROM users WHERE archived_at IS NULL AND (role IN ('admin','superadmin') OR telegram_id=?
        OR instr(?,','||id||',')>0)""",
        (get_primary_admin_telegram_id(), "," + os.getenv("TT_MODERATOR_IDS", "").replace(" ", "") + ","),
    )
    return [dict(r) for r in rows if is_staff(r)]


BASE = """SELECT t.*,coalesce(p.display_name,u.display_name,u.telegram_username,'#'||t.owner) name,u.telegram_id,
 (SELECT count(*) FROM ticket_posts m WHERE m.ticket=t.id AND m.staff!=? AND m.id>coalesce(r.last_id,0)) unread
 FROM tickets t JOIN users u ON u.id=t.owner LEFT JOIN prediction_profiles p ON p.user_id=u.id
 LEFT JOIN ticket_reads r ON r.ticket=t.id AND r.reader=? WHERE (?=1 OR t.owner=?)"""


async def lookup(conn, uid, staff, tid):
    row = await one(conn, BASE + " AND t.id=?", (staff, uid, staff, uid, tid))
    if not row:
        raise HTTPException(404)
    return dict(row)


def visible(ticket, staff):
    if not staff:
        ticket.pop("assigned", None)
        ticket.pop("telegram_id", None)
    return ticket


async def inbox(uid, staff=False, state="open", category="", q="", page=0):
    conn = db.conn
    user = await identity(conn, uid, staff)
    clauses = {"mine": "t.assigned=? AND t.state!='closed'", "open": "t.state!='closed'", "all": "1=1"}
    sql = BASE + " AND " + clauses.get(state, "t.state=?")
    args = [staff, uid, staff, uid]
    if state == "mine":
        args.append(uid)
    elif state not in clauses:
        args.append(state)
    if category:
        sql += " AND t.category=?"
        args.append(category)
    if q:
        sql += " AND (CAST(t.id AS TEXT)=? OR CAST(u.telegram_id AS TEXT)=? OR instr(casefold(coalesce(p.display_name,'')||' '||coalesce(u.display_name,'')||' '||coalesce(u.telegram_username,'')), casefold(?))>0)"
        args.extend([q.strip("#"), q, q])
    rows = await conn.execute_fetchall(
        sql + " ORDER BY t.touched DESC,t.id DESC LIMIT ? OFFSET ?", (*args, PAGE + 1, page * PAGE)
    )
    return {
        "items": [visible(dict(r), staff) for r in rows[:PAGE]],
        "more": len(rows) > PAGE,
        "staff": is_staff(user),
        "categories": CATEGORIES,
        "states": STATES,
        "team": [{"id": r["id"], "name": r["name"]} for r in await moderators(conn)] if staff else [],
    }


async def thread(uid, tid, staff=False, before=0):
    async with db.transaction() as conn:
        await identity(conn, uid, staff)
        t = await lookup(conn, uid, staff, tid)
        posts = await conn.execute_fetchall(
            """SELECT id,staff,body,kind,created,image IS NOT NULL file FROM ticket_posts
            WHERE ticket=? AND (?=0 OR id<?) ORDER BY id DESC LIMIT ?""",
            (tid, before, before, PAGE + 1),
        )
        if posts and not before:
            await conn.execute(
                "INSERT INTO ticket_reads VALUES(?,?,?) ON CONFLICT(ticket,reader) DO UPDATE SET last_id=excluded.last_id", (tid, uid, posts[0]["id"])
            )
        return {
            "ticket": visible(t, staff),
            "posts": [dict(r) for r in reversed(posts[:PAGE])],
            "more": len(posts) > PAGE,
        }


async def media(uid, tid, pid, staff=False):
    await identity(db.conn, uid, staff)
    await lookup(db.conn, uid, staff, tid)
    row = await one(db.conn, "SELECT image FROM ticket_posts WHERE ticket=? AND id=?", (tid, pid))
    if not row or not row[0]:
        raise HTTPException(404)
    return row[0]


async def submit(
    uid,
    nonce,
    *,
    tid=0,
    staff=False,
    action="post",
    category="",
    body="",
    image=None,
    revision=0,
    assigned=None,
):
    now = int(time.time())
    body = body.strip()
    if (
        action not in ("post", "assign", "close")
        or len(body) > 3000
        or (action == "post" and not body and not image)
    ):
        raise HTTPException(422)
    if not staff and (action != "post" or image and image.startswith(b"TXT\0")):
        raise HTTPException(403)
    async with db.transaction() as conn:
        await identity(conn, uid, staff)
        old = await one(conn, "SELECT ticket FROM ticket_posts WHERE actor=? AND nonce=?", (uid, nonce))
        if old:
            if tid and tid != old[0]:
                raise HTTPException(409)
            await lookup(conn, uid, staff, old[0])
            return old[0]
        if (
            await one(
                conn, "SELECT count(*) FROM ticket_posts WHERE actor=? AND created>?", (uid, now - 60)
            )
        )[0] >= (40 if staff else 8):
            raise HTTPException(429)
        new = not tid
        if new:
            if staff or category not in CATEGORIES:
                raise HTTPException(422)
            if (
                await one(
                    conn, "SELECT count(*) FROM tickets WHERE owner=? AND created>?", (uid, now - 3600)
                )
            )[0] >= 4:
                raise HTTPException(429)
            tid = (
                await conn.execute(
                    "INSERT INTO tickets(owner,category,touched,created) VALUES(?,?,?,?)",
                    (uid, category, now, now),
                )
            ).lastrowid
        t = await lookup(conn, uid, staff, tid)
        if t["state"] == "closed" or staff and t["revision"] != revision:
            raise HTTPException(409, "Closed or changed")
        if new and get_primary_admin_telegram_id():
            # A configured primary admin may not have opened the bot yet.
            await conn.execute(
                "INSERT OR IGNORE INTO users(telegram_id) VALUES(?)", (get_primary_admin_telegram_id(),)
            )
        team = await moderators(conn)
        active = {r["id"] for r in team}
        owner = t["assigned"] if t["assigned"] in active else None
        state = "new" if new else "staff"
        if staff:
            if action == "assign":
                if assigned not in active:
                    raise HTTPException(422)
                owner = assigned
                state = "working"
                body = ""
            else:
                if owner and owner != uid:
                    raise HTTPException(409)
                owner = uid
                state = "closed" if action == "close" else "user"
            await audit(conn, uid, "ticket." + action, ticket=tid, assigned=owner)
        await conn.execute(
            "UPDATE tickets SET revision=revision+1,state=?,assigned=?,touched=? WHERE id=?",
            (state, owner, now, tid),
        )
        post = (
            await conn.execute(
                """INSERT INTO ticket_posts(ticket,actor,staff,body,kind,image,created,nonce)
            VALUES(?,?,?,?,?,?,?,?)""",
                (tid, uid, staff, body, action, image, now, nonce),
            )
        ).lastrowid
        if state == "closed":
            await conn.execute("DELETE FROM ticket_drafts WHERE ticket=?", (tid,))
        targets = {t["owner"]} if staff and action != "assign" else {owner} if owner else active
        await conn.executemany(
            "INSERT INTO ticket_queue(post,recipient) VALUES(?,?)",
            [(post, target) for target in targets if target != uid],
        )
        return tid
