import asyncio
import base64
import json
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app.api.admin_api import AdminContext, require_admin_session, require_superadmin
from app.api.auth_api import require_hybrid_user_id
from app.db import db
from app.services import prediction_odds, coins, profile_avatar, shop, support
from app.services.hub import audit, enabled, one
from app.team_identity import favorite_team_name


def private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/api/hub", dependencies=[Depends(private)])
account = Depends(require_hybrid_user_id)


@router.get("/features")
async def features():
    return {key: enabled(key) for key in ("tickets", "guide", "colors", "tracks", "coins", "shop", "games")}


@router.get("/tickets")
async def tickets(
    uid: int = account,
    staff: bool = False,
    state: str = "open",
    category: str = "",
    page: int = Query(0, ge=0, le=100000),
):
    return await support.inbox(uid, staff, state, category, page=page)


class Search(BaseModel):
    state: str = "open"
    category: str = ""
    q: str = Field(max_length=80)
    page: int = Field(0, ge=0, le=100000)


@router.post("/tickets/search")
async def search(data: Search, uid: int = account):
    # Keep names and Telegram IDs out of HTTP access logs.
    return await support.inbox(uid, staff=True, **data.model_dump())


@router.get("/tickets/{tid}")
async def ticket(tid: int, uid: int = account, staff: bool = False, before: int = 0):
    return await support.thread(uid, tid, staff, before)


@router.get("/tickets/{tid}/{pid}")
async def file(tid: int, pid: int, uid: int = account, staff: bool = False):
    data = await support.media(uid, tid, pid, staff)
    txt = data.startswith(b"TXT\0")
    return {
        "type": "text/plain" if txt else "image/jpeg",
        "data": base64.b64encode(data[4:] if txt else data).decode(),
    }


class Message(BaseModel):
    staff: bool = False
    tid: int = Field(0, ge=0)
    action: Literal["post", "close", "assign"] = "post"
    category: str = ""
    body: str = Field("", max_length=3000)
    image: str = Field("", max_length=1900000)
    revision: int = 0
    assigned: int | None = None
    nonce: str = Field(min_length=8, max_length=80)


@router.post("/tickets")
async def send(data: Message, uid: int = account):
    await support.identity(db.conn, uid, data.staff)
    try:
        raw = base64.b64decode(data.image, validate=True)
    except ValueError:
        raise HTTPException(422, "Invalid attachment")
    image = await asyncio.to_thread(support.attachment, raw, data.staff)
    return {
        "id": await support.submit(
            uid, **{**data.model_dump(), "nonce": "web:" + data.nonce, "image": image}
        )
    }


@router.get("/fan")
async def fan(uid: int = account):
    row = await one(
        db.conn,
        """SELECT u.id,u.display_name,u.telegram_username,p.display_name nickname,
        f.guide_status,f.guide_step,f.team,f.season,f.team_colors,f.publish_results,f.experience,
        a.helmet,a.suit,a.background,h.drivers
        FROM users u LEFT JOIN prediction_profiles p ON p.user_id=u.id
        LEFT JOIN fan_preferences f ON f.user_id=u.id
        LEFT JOIN user_profile_avatars a ON a.user_id=u.id
        LEFT JOIN home_favorites h ON h.user_id=u.id
        WHERE u.id=? AND u.archived_at IS NULL""",
        (uid,),
    )
    if not row:
        raise HTTPException(404)
    year = datetime.now(UTC).year
    return {
        "id": uid,
        "season": year,
        "personal": await shop.personal(db.conn, uid),
        "name": row["display_name"] or "",
        "nickname": row["nickname"] or "",
        "username": row["telegram_username"],
        "avatar": {k: row[k] or v for k, v in profile_avatar.DEFAULT.items()},
        "team": row["team"] if row["season"] == year else None,
        "drivers": json.loads(row["drivers"] or "[]"),
        "colors": enabled("colors"),
        "team_colors": bool(row["team_colors"] and enabled("colors")),
        "experience": row["experience"],
        "publish_results": bool(row["publish_results"]),
        "first": enabled("guide") and not row["guide_status"],
        "step": row["guide_step"] or 1,
    }


class FanUpdate(BaseModel):
    name: str | None = Field(None, max_length=32)
    nickname: str | None = Field(None, max_length=40)
    avatar: dict[str, str] | None = None
    team: str | None = Field(None, max_length=100)
    drivers: list[str] | None = Field(None, max_length=2)
    season: int | None = None
    experience: Literal["new", "regular", "expert", ""] | None = None
    team_colors: bool | None = None
    publish_results: bool | None = None
    step: int | None = Field(None, ge=1, le=4)
    finish: Literal["completed", "skipped"] | None = None


@router.patch("/fan")
async def update_fan(data: FanUpdate, uid: int = account):
    team = favorite_team_name(data.team) if data.team else ""
    if team or data.drivers:
        from app.services.prediction_service import get_prediction_drivers

        if data.season != datetime.now(UTC).year:
            raise HTTPException(422)
        roster = await get_prediction_drivers(data.season)
        if team and team not in {favorite_team_name(d["constructorName"]) for d in roster}:
            raise HTTPException(422)
        if data.drivers and not set(data.drivers) <= {d["code"] for d in roster}:
            raise HTTPException(422)
    if data.avatar is not None:
        try:
            profile_avatar.validate(data.avatar)
        except ValueError:
            raise HTTPException(422)
    async with db.transaction() as conn:
        await conn.execute("INSERT OR IGNORE INTO fan_preferences(user_id) VALUES(?)", (uid,))
        if data.name and (len(data.name.strip()) < 2 or any(ord(c) < 32 for c in data.name)):
            raise HTTPException(422)
        if data.name:
            await conn.execute("UPDATE users SET display_name=? WHERE id=?", (data.name.strip(), uid))
        if data.nickname:
            from app.services.prediction_service import write_prediction_name

            try:
                await write_prediction_name(conn, uid, data.nickname)
            except ValueError:
                raise HTTPException(422)
        if data.avatar:
            await conn.execute(
                "INSERT INTO user_profile_avatars(user_id,helmet,suit,background) VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET helmet=excluded.helmet,suit=excluded.suit,background=excluded.background",
                (uid, data.avatar["helmet"], data.avatar["suit"], data.avatar["background"]),
            )
        if data.team is not None or data.drivers is not None:
            current = await one(conn, "SELECT * FROM home_favorites WHERE user_id=?", (uid,))
            drivers = (
                list(dict.fromkeys(data.drivers))
                if data.drivers is not None
                else json.loads(current["drivers"])
                if current
                else []
            )
            teams = json.loads(current["teams"]) if current else []
            if data.team is not None:
                teams = [team] if team else []
                await conn.execute(
                    "UPDATE fan_preferences SET team=?,season=? WHERE user_id=?", (team, data.season, uid)
                )
            await conn.executemany(
                "INSERT OR IGNORE INTO favorite_drivers(user_id,driver_code) VALUES(?,?)",
                [(uid, d) for d in drivers],
            )
            await conn.executemany(
                "INSERT OR IGNORE INTO favorite_teams(user_id,constructor_name) VALUES(?,?)",
                [(uid, d) for d in teams],
            )
            await conn.execute(
                "INSERT INTO home_favorites(user_id,drivers,teams) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET drivers=excluded.drivers,teams=excluded.teams",
                (uid, json.dumps(drivers), json.dumps(teams)),
            )
        for key in ("experience", "team_colors", "publish_results"):
            value = getattr(data, key)
            if value is not None:
                await conn.execute(f"UPDATE fan_preferences SET {key}=? WHERE user_id=?", (value, uid))
        if enabled("guide"):
            saved = await one(
                conn, "SELECT guide_status,guide_step FROM fan_preferences WHERE user_id=?", (uid,)
            )
            if not saved["guide_status"] and (
                (data.step or 1) > max(1, saved["guide_step"]) + 1
                or data.finish == "completed"
                and saved["guide_step"] != 4
            ):
                raise HTTPException(409)
            changed = await conn.execute(
                """UPDATE fan_preferences SET guide_step=coalesce(?,guide_step),guide_status=?
                WHERE user_id=? AND guide_status IS NULL""",
                (data.step, data.finish, uid),
            )
            if changed.rowcount and data.finish == "completed":
                from app.services.coins import reward

                await reward(conn, uid, "onboarding", "guide")
    return await fan(uid)


Units = Annotated[int, Field(strict=True, ge=0, le=10000)]


class Policy(BaseModel):
    version: int
    places: list[Units] = Field(min_length=10, max_length=10)
    early: Units
    onboarding: Units
    game: Units
    daily_limit: Units
    weekly_limit: Units
    streak: Units
    rounds: int = Field(ge=2, le=50)
    achievement: Units
    daily: Units
    event: Units


@router.get("/rules")
async def rules():
    if not enabled("coins"):
        return None
    row = await one(db.conn, "SELECT rules,version FROM tt_policy WHERE id=1")
    return dict(**json.loads(row["rules"]), version=row["version"], shop=enabled("shop"))


@router.patch("/rules")
async def update_policy(data: Policy, admin: Annotated[AdminContext, Depends(require_admin_session)]):
    payload = data.model_dump(exclude={"version"})
    async with db.transaction() as conn:
        changed = await conn.execute(
            "UPDATE tt_policy SET rules=?,version=version+1 WHERE version=?",
            (json.dumps(payload), data.version),
        )
        if not changed.rowcount:
            raise HTTPException(409)
        await audit(conn, admin.id, "coins.rules", **payload)
    return await rules()


@router.get("/wallet")
async def wallet(uid: int = account, before: int = 0):
    if not enabled("coins"):
        return None
    rows = await db.conn.execute_fetchall(
        """SELECT l.id,l.amount,l.balance,l.debt,l.kind,l.reference,l.created
        FROM tt_ledger l JOIN tt_wallet w ON l.wallet=w.id WHERE w.owner=? AND (?=0 OR l.id<?)
        ORDER BY l.id DESC LIMIT 31""",
        (uid, before, before),
    )
    history = [dict(r) for r in rows[:30]]
    for entry in history:
        if entry["kind"] == "game":
            entry["reference"] = entry["reference"].split("/")[0]
    return dict(
        **await coins.balance(db.conn, uid),
        history=history,
        more=len(rows) > 30,
        rules=await rules(),
        shop=enabled("shop"),
    )


class Correction(BaseModel):
    transaction: int
    reason: str = Field(min_length=4, max_length=180)


@router.post("/reverse")
async def reverse(data: Correction, admin: Annotated[AdminContext, Depends(require_superadmin)]):
    async with db.transaction() as conn:
        row = await one(
            conn,
            """SELECT w.owner,l.* FROM tt_ledger l JOIN tt_wallet w ON w.id=l.wallet WHERE l.id=?""",
            (data.transaction,),
        )
        if not row:
            raise HTTPException(404)
        if row["kind"] == "purchase":
            item = int(row["reference"].split("/")[0])
            await conn.execute(
                "DELETE FROM tt_inventory WHERE user_id=? AND item=? AND purchase=?",
                (row["owner"], item, row["id"]),
            )
        if row["kind"] == "correction" or row["kind"].startswith("bet"):
            raise HTTPException(409)
        changed = await coins.post(
            conn,
            row["owner"],
            "correction",
            str(row["id"]),
            -row["amount"],
            "reverse:" + str(row["id"]),
            correction=True,
        )
        if changed:
            await audit(conn, admin.id, "coins.reverse", **data.model_dump())
        return {"changed": changed}


class Purchase(BaseModel):
    item: int
    action: Literal["buy", "equip", "remove"]
    version: int
    nonce: str = Field(min_length=8, max_length=80)


class Item(BaseModel):
    id: int = 0
    version: int = 0
    category: Literal["title", "frame", "background", "theme", "livery", "helmet", "suit", "highlight"]
    name: str = Field(min_length=2, max_length=40)
    english: str = Field(min_length=2, max_length=40)
    color: str = Field(pattern="^#[0-9a-fA-F]{6}$")
    price: int = Field(gt=0, le=100000)
    rarity: Literal["common", "rare", "epic", "legendary", "limited"]
    active: bool
    start: int | None = Field(None, ge=0, le=4102444800)
    end: int | None = Field(None, ge=0, le=4102444800)


@router.get("/shop")
async def catalog(uid: int = account):
    return await shop.catalog(uid)


@router.post("/shop")
async def buy(data: Purchase, uid: int = account):
    await shop.change(uid, **data.model_dump())
    return await shop.catalog(uid)


@router.get("/catalog")
async def admin_catalog(admin: Annotated[AdminContext, Depends(require_admin_session)]):
    return await shop.catalog(admin.id, True)


@router.post("/catalog")
async def edit_catalog(data: Item, admin: Annotated[AdminContext, Depends(require_admin_session)]):
    shop.check()
    await shop.edit(admin.id, data)
    return await shop.catalog(admin.id, True)


class BettingSettings(BaseModel):
    version: int
    rules: prediction_odds.Rules


@router.get("/betting")
async def betting_settings(admin: Annotated[AdminContext, Depends(require_admin_session)]):
    config, version = await prediction_odds.config(db.conn)
    return BettingSettings(version=version, rules=config)


@router.patch("/betting")
async def update_betting(data: BettingSettings, admin: Annotated[AdminContext, Depends(require_admin_session)]):
    async with db.transaction() as conn:
        changed = await conn.execute(
            "UPDATE tt_bet_config SET rules=?,version=version+1 WHERE id=1 AND version=?",
            (data.rules.model_dump_json(), data.version))
        if not changed.rowcount:
            raise HTTPException(409, "Настройки изменились. Обновите данные.")
        await audit(conn, admin.id, "coins.betting", **data.model_dump())
    return BettingSettings(version=data.version+1, rules=data.rules)
