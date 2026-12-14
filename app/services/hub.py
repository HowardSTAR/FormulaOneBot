import json
import os

from app.services.activity_service import utc_iso


def enabled(name):
    return os.getenv("TT_" + name.upper(), "1").lower() not in {"0", "false", "off"}


async def one(conn, sql, args=()):
    async with conn.execute(sql, args) as cursor:
        return await cursor.fetchone()


async def audit(conn, uid, action, **data):
    await conn.execute(
        "INSERT INTO admin_audit_log(actor_user_id,action,details_json,created_at) VALUES(?,?,?,?)",
        (uid, action, json.dumps(data), utc_iso()),
    )
