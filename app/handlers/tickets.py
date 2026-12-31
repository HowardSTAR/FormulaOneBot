"""Support commands require a private, explicitly correlated chat message."""

import asyncio
import hashlib
import time
from datetime import UTC, datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import ForceReply
from fastapi import HTTPException

from app.db import db, get_or_create_user
from app.services import support as desk
from app.services.hub import enabled, one
from app.services.ticket_delivery import bind, keys, send_file
from app.utils.localized_text import bot_text as tr
from app.utils.safe_send import safe_answer_callback

router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")


def back():
    return (tr("Поддержка"), "menu")


def label(t):
    return (
        f"#{t['id']} · {t['name']} · "
        + tr(desk.CATEGORIES[t["category"]])
        + " · "
        + tr(desk.STATES[t["state"]])
    )


@router.message(Command("support"))
async def menu(message):
    if message.chat.type != "private":
        return
    if not enabled("tickets"):
        return await message.answer(tr("Поддержка временно недоступна"))
    uid = await get_or_create_user(message.chat.id)
    user = await desk.identity(db.conn, uid)
    rows = [
        (tr("Новое обращение"), "new"),
        (tr("Открытые"), "list:0:open:0"),
        (tr("Закрытые"), "list:0:closed:0"),
    ]
    if desk.is_staff(user):
        rows.append((tr("Управление обращениями"), "admin"))
    sent = await message.answer(tr("Поддержка"), reply_markup=keys(*rows))
    await bind(sent, uid, False, action="choose")


async def listing(message, uid, staff, state, page=0, q="", category="", search=0):
    box = await desk.inbox(uid, staff, state, category, q, page)
    rows = []
    for t in box["items"]:
        date = datetime.fromtimestamp(t["touched"], UTC).strftime("%d.%m %H:%M")
        rows.append((f"{t['unread']} • {label(t)} · {date}", f"view:{int(staff)}:{t['id']}"))
    if page or box["more"]:
        if q and not search:
            async with db.transaction() as conn:
                search = (
                    await conn.execute(
                        "INSERT INTO ticket_search(uid,query,created) VALUES(?,?,?)",
                        (uid, q, int(time.time())),
                    )
                ).lastrowid
        for offset, title in ((-1, "Назад"), (1, "Далее")):
            if offset < 0 and not page or offset > 0 and not box["more"]:
                continue
            rows.append((tr(title), f"list:{int(staff)}:{state}:{page + offset}:{category}:{search}"))
    rows.append((tr("Управление обращениями"), "admin") if staff else back())
    await message.answer(
        tr("Обращения · непрочитанные · UTC") if box["items"] else tr("Обращений нет"),
        reply_markup=keys(*rows),
    )


async def show(message, uid, staff, tid, before=0):
    data = await desk.thread(uid, tid, staff, before)
    t = data["ticket"]
    await message.answer(label(t), parse_mode=None)
    for post in data["posts"]:
        prefix = tr("Поддержка" if post["staff"] else "Пользователь")
        if post["kind"] != "post":
            prefix = tr("Обращение закрыто" if post["kind"] == "close" else "Назначен ответственный")
        sent = await message.answer(f"#{tid} · {prefix}\n{post['body']}", parse_mode=None)
        if post["file"]:
            await send_file(message, await desk.media(uid, tid, post["id"], staff))
        if t["state"] != "closed":
            await bind(sent, uid, staff, t)
    key = f"{int(staff)}:{tid}"
    rows = [(tr("История переписки"), "view:" + key)]
    if data["more"]:
        rows.append((tr("Ранее"), f"view:{key}:{data['posts'][0]['id']}"))
    if staff:
        rows.append((tr("Информация о пользователе"), "info:" + key))
    if t["state"] != "closed":
        rows.insert(0, (tr("Ответить"), "post:" + key))
        if staff:
            rows.extend(
                [
                    (tr("Назначить себе"), f"assign:{key}:{t['revision']}:{uid}"),
                    (tr("Передать"), "transfer:" + key),
                    (tr("Закрыть обращение"), "close:" + key),
                ]
            )
    elif not staff:
        rows.append((tr("Новое обращение"), "new"))
    rows.append((tr("Выбрать другое обращение"), "admin" if staff else "menu"))
    menu_message = await message.answer(label(t), parse_mode=None, reply_markup=keys(*rows))
    if t["state"] != "closed":
        await bind(menu_message, uid, staff, t)


async def prompt(message, uid, staff, action, t=None, category=""):
    if t and t["state"] == "closed":
        raise HTTPException(409)
    header = label(t) if t else tr(desk.CATEGORIES[category]) if category else tr("Поиск")
    hint = {
        "post": "Ответьте на это сообщение текстом или фото до 1,4 МБ.",
        "search": "Имя, Telegram ID или номер обращения",
        "close": "Укажите причину или отправьте «-» без причины.",
    }[action]
    await message.answer(
        header,
        parse_mode=None,
        reply_markup=keys((tr("Назад"), "new" if category else "menu"), (tr("Отмена"), "menu")),
    )
    sent = await message.answer(
        header + "\n" + tr(hint), parse_mode=None, reply_markup=ForceReply(selective=True)
    )
    await bind(sent, uid, staff, t, action, category)


async def dispatch(message, uid, parts, nonce):
    action, *args = parts
    if action == "menu":
        return await menu(message)
    if action == "new":
        return await message.answer(
            tr("Категория"),
            reply_markup=keys(*[(tr(v), "create:" + k) for k, v in desk.CATEGORIES.items()], back()),
        )
    if action == "create":
        return await prompt(message, uid, False, "post", category=args[0])
    if action in ("confirm", "discard"):
        row = await one(
            db.conn,
            "SELECT * FROM ticket_drafts WHERE token=? AND uid=? AND chat=? AND created>?",
            (args[0], uid, message.chat.id, time.time() - 1800),
        )
        if not row:
            raise HTTPException(409)
        if action == "confirm":
            tid = await desk.submit(
                uid,
                "bot:" + args[0],
                **{k: row[k] for k in ("staff", "action", "category", "body", "revision", "image")},
                tid=row["ticket"],
            )
        async with db.transaction() as conn:
            await conn.execute("DELETE FROM ticket_drafts WHERE token=?", (args[0],))
        if action == "discard":
            return await menu(message)
        return await message.answer(
            tr("Сохранено") + f" · #{tid}",
            reply_markup=keys((tr("Открыть"), f"view:{row['staff']}:{tid}"), back()),
        )
    staff = action in ("admin", "search", "filter") or args[0] == "1"
    await desk.identity(db.conn, uid, staff)
    if action == "admin":
        rows = [
            (tr(name), "list:1:" + k + ":0")
            for k, name in [
                ("new", "Новые"),
                ("open", "Открытые"),
                ("mine", "Мои обращения"),
                ("staff", "Ждём поддержки"),
                ("user", "Ждём пользователя"),
                ("working", "В работе"),
                ("closed", "Закрытые"),
            ]
        ]
        sent = await message.answer(
            tr("Управление обращениями"),
            reply_markup=keys(*rows, (tr("Поиск"), "search"), (tr("Категория"), "filter"), back()),
        )
        return await bind(sent, uid, True, action="choose")
    if action == "filter":
        return await message.answer(
            tr("Категория"),
            reply_markup=keys(*[(tr(v), "list:1:all:0:" + k) for k, v in desk.CATEGORIES.items()], back()),
        )
    if action == "search":
        return await prompt(message, uid, True, "search")
    if action == "list":
        search = int(args[4]) if len(args) > 4 else 0
        q = ""
        if search:
            saved = await one(
                db.conn,
                "SELECT query FROM ticket_search WHERE id=? AND uid=? AND created>?",
                (search, uid, time.time() - 1800),
            )
            if not staff or not saved:
                raise HTTPException(409)
            q = saved[0]
        return await listing(
            message, uid, staff, args[1], int(args[2]), q, args[3] if len(args) > 3 else "", search
        )
    tid = int(args[1])
    if action == "view":
        return await show(message, uid, staff, tid, int(args[2]) if len(args) > 2 else 0)
    t = await desk.lookup(db.conn, uid, staff, tid)
    if action == "post" or staff and action == "close":
        return await prompt(message, uid, staff, action, t)
    if not staff:
        raise HTTPException(403)
    if action == "info":
        return await message.answer(
            f"{label(t)}\nID {t['owner']} · Telegram {t['telegram_id'] or '—'}", parse_mode=None
        )
    if action == "transfer":
        return await message.answer(
            label(t),
            parse_mode=None,
            reply_markup=keys(
                *[
                    (r["name"], f"assign:1:{tid}:{t['revision']}:{r['id']}")
                    for r in await desk.moderators(db.conn)
                ]
            ),
        )
    if action == "assign":
        await desk.submit(
            uid,
            "assign:" + nonce,
            staff=True,
            action="assign",
            tid=tid,
            revision=int(args[2]),
            assigned=int(args[3]),
        )
        await show(message, uid, True, tid)


async def failed(message):
    await message.answer(
        tr("Действие недоступно. Проверьте статус обращения, вложение и повторите позже."),
        reply_markup=keys(back()),
    )


@router.callback_query(F.data.startswith("tt:"))
async def click(callback):
    await safe_answer_callback(callback)
    if callback.from_user.id != callback.message.chat.id:
        return
    try:
        uid = await get_or_create_user(callback.from_user.id)
        await desk.identity(db.conn, uid)
        await dispatch(callback.message, uid, callback.data.split(":")[1:], callback.id)
    except (HTTPException, ValueError, KeyError, IndexError, OverflowError):
        await failed(callback.message)


async def context(message):
    if (
        not enabled("tickets")
        or not message.reply_to_message
        or message.from_user.id != message.chat.id
        or (message.text or "").startswith("/")
    ):
        return False
    row = await one(
        db.conn,
        """SELECT r.* FROM ticket_routes r JOIN users u ON u.id=r.uid AND u.telegram_id=r.chat
        WHERE chat=? AND message=? AND created>?""",
        (message.chat.id, message.reply_to_message.message_id, time.time() - 30 * 86400),
    )
    return {"route": dict(row)} if row else False


@router.message(context)
async def reply(message, route):
    uid, staff, tid = route["uid"], route["staff"], route["ticket"]
    body = (message.text or message.caption or "").strip()
    try:
        await desk.identity(db.conn, uid, staff)
        if route["action"] == "choose":
            return await listing(message, uid, staff, "open")
        if route["action"] == "search":
            return await listing(message, uid, True, "all", q=body[:80])
        t = await desk.lookup(db.conn, uid, staff, tid) if tid else None
        if t and t["state"] == "closed":
            return await show(message, uid, staff, tid)
        if t and staff and t["revision"] != route["revision"]:
            raise HTTPException(409)
        media = message.photo[-1] if message.photo else message.document
        data = None
        if media and route["action"] == "post":
            if not media.file_size or media.file_size > desk.MAX_SIZE:
                raise HTTPException(413)
            raw = (await message.bot.download(media)).read()
            if not raw:
                raise HTTPException(422, "Empty attachment")
            if staff and message.document and media.mime_type == "text/plain":
                raw = b"TXT\0" + raw
            data = await asyncio.to_thread(desk.attachment, raw, staff)
        if len(body) > 3000 or not body and not data:
            raise HTTPException(422)
        if route["action"] == "close" and body == "-":
            body = ""
        # Telegram retries can deliver the very same update more than once.
        token = hashlib.sha256(f"{uid}:{message.chat.id}:{message.message_id}".encode()).hexdigest()[:26]
        async with db.transaction() as conn:
            if (
                await one(
                    conn,
                    "SELECT count(*) FROM ticket_drafts WHERE uid=? AND created>?",
                    (uid, time.time() - 1800),
                )
            )[0] >= 12:
                raise HTTPException(429)
            await conn.execute(
                "INSERT OR IGNORE INTO ticket_drafts VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    token,
                    message.chat.id,
                    uid,
                    route["action"],
                    tid,
                    route["category"],
                    route["revision"],
                    staff,
                    body,
                    data,
                    int(time.time()),
                ),
            )
        name = label(t) if t else tr(desk.CATEGORIES[route["category"]])
        confirm = tr("Закрыть обращение" if route["action"] == "close" else "Отправить")
        await message.reply(
            f"{confirm} · {name}\n{body}",
            parse_mode=None,
            reply_markup=keys((confirm, "confirm:" + token), (tr("Отмена"), "discard:" + token)),
        )
    except (HTTPException, TelegramAPIError, OSError):
        await failed(message)


@router.message(Command("coins"))
async def wallet(message):
    if message.chat.type != "private":
        return
    from app.services.coins import balance

    if not enabled("coins"):
        return await message.answer(tr("TT Coins временно недоступны"))
    uid = await get_or_create_user(message.chat.id)
    data = await balance(db.conn, uid)
    await message.answer(f"TT Coins · {data['balance']}", parse_mode=None)
