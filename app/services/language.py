from typing import Literal

from app.db import db


Language = Literal["ru", "en"]


async def get_language(user_id: int) -> Language | None:
    await db.connect()
    async with db.conn.execute("SELECT language FROM users WHERE id = ?", (user_id,)) as cursor:
        row = await cursor.fetchone()
    return row["language"] if row is not None else None


async def set_language(user_id: int, language: Language) -> None:
    async with db.transaction() as conn:
        await conn.execute("UPDATE users SET language = ? WHERE id = ?", (language, user_id))
