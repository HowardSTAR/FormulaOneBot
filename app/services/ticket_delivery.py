import logging
import time

from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from fastapi import HTTPException

from app.db import db
from app.services import support as desk
from app.services.hub import enabled
from app.utils.localized_text import bot_locale
from app.utils.localized_text import bot_text as tr

logger = logging.getLogger(__name__)


def keys(*rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=name, callback_data="tt:" + action)] for name, action in rows
        ]
    )


async def bind(message, uid, staff, t=None, action="post", category=""):
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO ticket_routes VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(chat,message) DO UPDATE SET uid=excluded.uid,action=excluded.action,ticket=excluded.ticket,category=excluded.category,revision=excluded.revision,staff=excluded.staff,created=excluded.created",
            (
                message.chat.id,
                message.message_id,
                uid,
                action,
                (t or {}).get("id", 0),
                category,
                (t or {}).get("revision", 0),
                staff,
                int(time.time()),
            ),
        )
        if t and t["state"] != "closed" and message.reply_markup:
            await conn.execute(
                "INSERT OR IGNORE INTO ticket_buttons VALUES(?,?,?)",
                (message.chat.id, message.message_id, t["id"]),
            )


async def deliver(bot, row):
    uid = row["recipient"]
    staff = not row["staff"] or row["kind"] == "assign"
    user = await desk.identity(db.conn, uid, staff)
    chat = user["telegram_id"]
    t = await desk.lookup(db.conn, uid, staff, row["ticket"])
    if not chat or staff and t["assigned"] and t["assigned"] != uid:
        return
    tid = t["id"]
    with bot_locale(user["language"] or "ru"):
        heading = (
            f"#{tid} · {t['name']} · " + tr(desk.CATEGORIES[t["category"]])
            if staff
            else tr(
                "Обращение #{{0}} закрыто"
                if row["kind"] == "close"
                else "Ответ поддержки по обращению #{{0}}",
                str(tid),
            )
        )
        actions = [(tr("История переписки"), f"view:{int(staff)}:{tid}")]
        if t["state"] != "closed":
            actions.insert(0, (tr("Ответить"), f"post:{int(staff)}:{tid}"))
        elif not staff:
            actions.append((tr("Новое обращение"), "new"))
        text = heading + "\n" + row["body"]
        if row["image"]:
            text += "\n" + tr("Вложение доступно в истории.")
        sent = await bot.send_message(chat, text, parse_mode=None, reply_markup=keys(*actions))
        await bind(sent, uid, staff, t)


async def drain_tickets(bot):
    if not enabled("tickets"):
        return
    now = int(time.time())
    rows = await db.conn.execute_fetchall(
        """SELECT q.*,p.staff,p.body,p.ticket,p.kind,p.image IS NOT NULL image FROM ticket_queue q
        JOIN ticket_posts p ON p.id=q.post WHERE q.due<=? AND attempts<6 ORDER BY post LIMIT 12""",
        (now,),
    )
    for row in rows:
        # Lease the delivery before network I/O so another worker cannot take it.
        async with db.transaction() as conn:
            claim = await conn.execute(
                "UPDATE ticket_queue SET due=? WHERE post=? AND recipient=? AND due<=?",
                (now + 120, row["post"], row["recipient"], now),
            )
            if not claim.rowcount:
                continue
        try:
            await deliver(bot, row)
        except HTTPException:
            pass
        except (TelegramAPIError, OSError) as exc:
            logger.warning("Support delivery failed (%s)", type(exc).__name__)
            async with db.transaction() as conn:
                await conn.execute(
                    "UPDATE ticket_queue SET attempts=attempts+1,due=? WHERE post=? AND recipient=?",
                    (now + 30 * 2 ** row["attempts"], row["post"], row["recipient"]),
                )
            continue
        async with db.transaction() as conn:
            await conn.execute(
                "DELETE FROM ticket_queue WHERE post=? AND recipient=?", (row["post"], row["recipient"])
            )
    # Telegram may reject edits on expired/deleted messages. submit() is authoritative.
    buttons = await db.conn.execute_fetchall("""SELECT chat,message FROM ticket_buttons b
        JOIN tickets t ON b.ticket=t.id WHERE t.state='closed' LIMIT 12""")
    for chat, message in buttons:
        try:
            await bot.edit_message_reply_markup(chat_id=chat, message_id=message, reply_markup=None)
        except (TelegramAPIError, OSError) as exc:
            logger.info("Support markup expired (%s)", type(exc).__name__)
        async with db.transaction() as conn:
            await conn.execute("DELETE FROM ticket_buttons WHERE chat=? AND message=?", (chat, message))
    if rows or now % 300 < 10:
        async with db.transaction() as conn:
            await conn.execute("DELETE FROM ticket_search WHERE created<?", (now - 1800,))
            await conn.execute("DELETE FROM ticket_drafts WHERE created<?", (now - 1800,))
            await conn.execute("DELETE FROM ticket_routes WHERE created<?", (now - 30 * 86400,))


async def send_file(message, data):
    if data.startswith(b"TXT\0"):
        await message.answer_document(BufferedInputFile(data[4:], filename="support.txt"))
    else:
        await message.answer_photo(BufferedInputFile(data, filename="support.jpg"))
