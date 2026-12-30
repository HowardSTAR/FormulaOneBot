import time

from fastapi import HTTPException

from app.db import db
from app.services import coins
from app.services.hub import audit, enabled, one


def check():
    if not enabled("shop") or not enabled("coins"):
        raise HTTPException(404)


async def catalog(uid, admin=False):
    check()
    now = int(time.time())
    rows = await db.conn.execute_fetchall(
        """SELECT i.*,v.purchase IS NOT NULL owned,coalesce(v.equipped,0) equipped
        FROM tt_items i LEFT JOIN tt_inventory v ON i.id=v.item AND v.user_id=?
        WHERE ?=1 OR v.purchase IS NOT NULL OR (i.active=1 AND coalesce(i.start,?)<=? AND (i.end IS NULL OR i.end>?))
        ORDER BY i.price,i.id""",
        (uid, admin, now, now, now),
    )
    items = [dict(r) for r in rows]
    for item in items:
        for flag in ("owned", "active", "equipped"):
            item[flag] = bool(item[flag])
    return {"items": items, **await coins.balance(db.conn, uid)}


async def change(uid, item, action, version, nonce):
    check()
    async with db.transaction() as conn:
        now = int(time.time())
        row = await one(conn, "SELECT * FROM tt_items WHERE id=?", (item,))
        if not row:
            raise HTTPException(404)
        category = row["category"]
        owned = await one(conn, "SELECT * FROM tt_inventory WHERE user_id=? AND item=?", (uid, item))
        if action == "buy":
            if owned:
                return
            if (
                version != row["version"]
                or not row["active"]
                or (row["start"] or 0) > now
                or row["end"] is not None
                and row["end"] <= now
            ):
                raise HTTPException(409)
            key = "purchase:" + nonce
            if not await coins.post(conn, uid, "purchase", f"{item}/{row['name']}", -row["price"], key):
                return
            purchase = await one(
                conn,
                "SELECT l.id FROM tt_ledger l JOIN tt_wallet w ON w.id=l.wallet WHERE w.owner=? AND l.nonce=?",
                (uid, key),
            )
            await conn.execute(
                "INSERT INTO tt_inventory(user_id,item,category,purchase) VALUES(?,?,?,?)",
                (uid, item, category, purchase[0]),
            )
        elif action in ("equip", "remove"):
            if not owned:
                raise HTTPException(403)
            if action == "equip":
                await conn.execute(
                    "UPDATE tt_inventory SET equipped=0 WHERE user_id=? AND category=?", (uid, category)
                )
            await conn.execute(
                "UPDATE tt_inventory SET equipped=? WHERE user_id=? AND item=?",
                (action == "equip", uid, item),
            )
        else:
            raise HTTPException(422)


async def edit(actor, data):
    if data.start is not None and data.end is not None and data.end <= data.start:
        raise HTTPException(422)
    values = (
        data.name,
        data.english,
        data.color,
        data.price,
        data.rarity,
        data.active,
        data.start,
        data.end,
    )
    async with db.transaction() as conn:
        if data.id:
            changed = await conn.execute(
                """UPDATE tt_items SET name=?,english=?,color=?,price=?,rarity=?,active=?,start=?,"end"=?,version=version+1
                WHERE id=? AND version=? AND category=?""",
                (*values, data.id, data.version, data.category),
            )
            if not changed.rowcount:
                raise HTTPException(409)
            item = data.id
        else:
            item = (
                await conn.execute(
                    """INSERT INTO tt_items(name,english,color,price,rarity,active,start,"end",category)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                    (*values, data.category),
                )
            ).lastrowid
        await audit(conn, actor, "shop.edit", item=item, values=data.model_dump())


async def personal(conn, uid):
    """Only the account owner receives local theme and game choices."""
    if not enabled("shop") or not enabled("coins"):
        return {}
    rows = await conn.execute_fetchall(
        """SELECT i.category,i.color FROM tt_inventory v JOIN tt_items i ON i.id=v.item
           WHERE v.user_id=? AND v.equipped=1 AND i.category IN ('theme','livery')""",
        (uid,),
    )
    return {row["category"]: row["color"] for row in rows}


async def decorate(conn, people):
    if not enabled("shop") or not enabled("coins"):
        return
    rows = await conn.execute_fetchall("""SELECT v.user_id,i.category,i.color,i.name,i.english,i.rarity
        FROM tt_inventory v JOIN tt_items i ON i.id=v.item WHERE v.equipped=1
        AND i.category NOT IN ('theme','livery')""")
    for row in rows:
        if row["user_id"] in people:
            people[row["user_id"]].setdefault("cosmetics", {})[row["category"]] = {
                k: row[k] for k in ("color", "name", "english", "rarity")
            }
