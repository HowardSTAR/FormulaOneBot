"""Atomic TT Coin wagers shared by private Telegram dialogs and the web."""

import json
import time
from datetime import UTC, datetime

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.db import db
from app.services import coins
from app.services import prediction_odds as model
from app.services.hub import enabled, one
from app.services.prediction_service import (
    PREDICTION_FIELDS,
    SPRINT_FIELDS,
    first_retirement_winners,
    get_prediction_context,
    get_prediction_window,
    get_season_schedule_short_async,
    parse_utc,
    stage_top,
)


class Wager(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    choice: str = Field(min_length=1, max_length=24)
    stake: int = Field(ge=1, le=10000)
    odds: int = Field(ge=100, le=50000)


class TitleAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(max_length=100)
    yes: bool | None


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    season: int
    round: int
    version: int = Field(ge=0)
    picks: dict[str, str | bool | None] = Field(max_length=11)
    championship: dict[str, TitleAnswer] = Field(default_factory=dict, max_length=2)
    bets: dict[str, Wager] = Field(max_length=12)


def check_context(ctx, season, rnd):
    cutoff = parse_utc(ctx.get("deadline_utc"))
    if (
        not ctx.get("is_open")
        or (season, rnd) != (ctx.get("season"), ctx.get("round"))
        or not cutoff
        or time.time() >= cutoff.timestamp()
    ):
        raise HTTPException(409, "Приём закрыт или этап изменился.")


async def draft(conn, uid, key):
    row = await one(
        conn,
        "SELECT version,payload FROM prediction_drafts WHERE user_id=? AND season=? AND round=?",
        (uid, *key),
    )
    return dict(version=row[0] if row else 0, **(json.loads(row[1]) if row and row[1] else {}))


async def write_draft(conn, uid, key, version, payload=None):
    if version is not None and (await draft(conn, uid, key))["version"] != version:
        raise HTTPException(409, "Прогноз изменён в другом окне. Откройте его заново.")
    row = await one(
        conn,
        """INSERT INTO prediction_drafts VALUES(?,?,?,1,?)
        ON CONFLICT(user_id,season,round) DO UPDATE SET version=prediction_drafts.version+1,
        payload=excluded.payload RETURNING version""",
        (uid, *key, json.dumps(payload) if payload else None),
    )
    return row[0]


async def save_draft(uid, ctx, data):
    if (
        not data.championship.keys() <= {"drivers", "constructors"}
        or not data.picks.keys() <= set(PREDICTION_FIELDS)
        or not data.bets.keys() <= set(model.MARKETS)
        or any(
            v is not None
            and (type(v) is not bool if k == "safety_car" else not isinstance(v, str) or len(v) > 12)
            for k, v in data.picks.items()
        )
    ):
        raise HTTPException(422, "Проверьте поля прогноза")
    async with db.transaction() as conn:
        check_context(ctx, data.season, data.round)
        return await write_draft(
            conn,
            uid,
            (data.season, data.round),
            data.version,
            data.model_dump(include={"bets", "picks", "championship"}),
        )


async def tickets(conn, uid, key):
    return {
        row["market"]: dict(row)
        for row in await conn.execute_fetchall(
            """SELECT b.market,b.choice,b.stake,b.odds,b.locked,b.status,b.paid,p.display_name AS name
           FROM tt_bets b LEFT JOIN prediction_profiles p ON b.market='contest' AND b.choice=p.user_id::text
           WHERE b.user_id=? AND b.season=? AND b.round=?""",
            (uid, *key),
        )
    }


async def board(uid, ctx):
    if not ctx.get("round"):
        return None
    key = ctx["season"], ctx["round"]
    rules, version = await model.config(db.conn)
    saved = await tickets(db.conn, uid, key)
    active = (
        enabled("coins")
        and rules.enabled
        and bool(rules.markets)
        and ctx["is_open"]
        and not ctx.get("bets_closed")
    )
    if not active and not saved:
        return None
    prices = await model.prices(db.conn, ctx, rules, version, time.time()) if active else {}
    people = []
    if active and "contest" in rules.markets:
        people = [
            r
            for r in await model.entrants(db.conn, key, rules, uid)
            if rules.allow_self or r["id"] != str(uid)
        ]
    floating = saved.get("contest")
    if floating and not floating["locked"]:
        # Keep the provisional quote current under the terms accepted by this user.
        original = await one(
            db.conn,
            "SELECT rules FROM tt_bets WHERE user_id=? AND season=? AND round=? AND market='contest'",
            (uid, *key),
        )
        if original:
            accepted = model.Rules.model_validate_json(original[0])
            pool = people if active and accepted == rules else await model.entrants(db.conn, key, accepted)
            for person in pool:
                if person["id"] == floating["choice"]:
                    floating["odds"] = person["odds"]
                    break
    wallet = await coins.balance(db.conn, uid)
    return {
        "active": active,
        "balance": wallet["balance"],
        "saved": saved,
        "prices": prices,
        "participants": people,
        "minimum": rules.minimum,
        "maximum": rules.maximum,
        "per_round": rules.per_round,
        "markets": rules.markets if active else [],
        "version": version,
    }


async def place(conn, uid, key, picks, wagers, context, version):
    old = await tickets(conn, uid, key)
    for field, row in old.items():
        if field != "contest" and row["status"] != "refund" and str(picks.get(field)) != row["choice"]:
            raise HTTPException(409, "На этот исход уже сделана ставка. Обновите прогноз.")
    if not wagers:
        return
    if not context:
        raise HTTPException(409, "Не указан этап")
    check_context(context, *key)
    rules, actual_version = await model.config(conn)
    if (
        not enabled("coins")
        or not rules.enabled
        or version != actual_version
        or context.get("bets_closed")
        or await one(conn, "SELECT 1 FROM prediction_round_results WHERE season=? AND round=?", key)
    ):
        raise HTTPException(409, "Условия ставок изменились. Обновите прогноз.")
    prices = await model.prices(conn, context, rules, actual_version, time.time())
    total = sum(row["stake"] for row in old.values())
    race = parse_utc(context.get("race_start_utc"))
    cutoff = parse_utc(context["deadline_utc"])
    if not race or race < cutoff:
        raise HTTPException(409, "Расписание временно недоступно")
    for field, raw in wagers.items():
        bet = Wager.model_validate(raw)
        if field not in rules.markets or field in old or not rules.minimum <= bet.stake <= rules.maximum:
            raise HTTPException(409, "Проверьте лимиты и уже принятые ставки.")
        total += bet.stake
        if total > rules.per_round:
            raise HTTPException(409, "Превышен лимит ставок на этап.")
        if field == "contest":
            candidates = await model.entrants(conn, key, rules)
            if (
                bet.choice == str(uid)
                and not rules.allow_self
                or not any(c["id"] == bet.choice for c in candidates)
            ):
                raise HTTPException(409, "Этот участник недоступен для ставки.")
            # Floating until close. Recompute from the pool, ignoring any client quote.
            odds = next(c["odds"] for c in candidates if c["id"] == bet.choice)
        else:
            odds = prices.get(field, {}).get(bet.choice)
            if bet.choice != str(picks.get(field)) or odds != bet.odds:
                raise HTTPException(409, "Коэффициент или выбор изменился. Обновите прогноз.")
        now = time.time()
        deadline = parse_utc(context.get("sprint_deadline_utc")) if field in SPRINT_FIELDS else cutoff
        if not deadline or now >= min(cutoff, deadline).timestamp():
            raise HTTPException(409, "Приём ставок закрыт.")
        row = await one(
            conn,
            """INSERT INTO tt_bets
            (season,round,user_id,market,choice,stake,odds,rules,created,cutoff,expires,locked)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
            (
                *key,
                uid,
                field,
                bet.choice,
                bet.stake,
                odds,
                rules.model_dump_json(),
                int(now),
                int(cutoff.timestamp()),
                int(race.timestamp()) + rules.refund_hours * 3600,
                int(field != "contest"),
            ),
        )
        ref = f"{key[0]}/{key[1]}/{field}"
        await coins.post(conn, uid, "bet", ref, -bet.stake, f"bet:{row[0]}")


async def resolve(conn, row, status, paid):
    if (row["status"], row["paid"]) == (status, paid):
        return
    revision = row["revision"] + 1
    delta = paid - row["paid"]
    kind = "bet_refund" if status == "refund" else "bet_adjustment" if row["revision"] else "bet_win"
    ref = f"{row['season']}/{row['round']}/{row['market']}"
    await coins.post(conn, row["user_id"], kind, ref, delta, f"bet:{row['id']}:{revision}", correction=True)
    await conn.execute(
        "UPDATE tt_bets SET paid=?,status=?,revision=?,locked=1 WHERE id=?",
        (paid, status, revision, row["id"]),
    )


async def settle(conn, season, rnd, *, event=None):
    key = season, rnd
    rows = await conn.execute_fetchall(
        "SELECT * FROM tt_bets WHERE season=? AND round=? AND status<>'refund' ORDER BY id", key
    )
    if not rows:
        return
    actual = await one(conn, "SELECT * FROM prediction_round_results WHERE season=? AND round=?", key)
    actual = dict(actual) if actual else {}
    winners = first_retirement_winners(actual)
    top = None
    if actual.get("winner_driver") and any(r["market"] == "contest" for r in rows):
        # The stage prize freezes tie-breaks across profile renames and reimports.
        award = await one(conn, "SELECT user_id FROM tt_awards WHERE season=? AND round=? AND place=1", key)
        if award and enabled("coins"):
            top = str(award["user_id"])
        else:
            leaders = await stage_top(conn, *key, 1)
            top = str(leaders[0]["user_id"]) if leaders else None
    final = {}
    now = time.time()
    event = event or {}
    cancelled = {"canceled", "cancelled", "abandoned"}
    void_all = event.get("is_cancelled") or event.get("race_status") in cancelled
    void = {
        field
        for field, status in (
            ("pole_driver", "qualifying_status"),
            ("sprint_pole_driver", "sprint_qualifying_status"),
            ("sprint_winner_driver", "sprint_status"),
        )
        if event.get(status) in cancelled
    }
    _, closing = get_prediction_window(event)
    postponed = event.get("is_postponed") or event.get("race_status") in {"postponed", "delayed"}
    race = parse_utc(event.get("race_start_utc"))
    for r in rows:
        field, choice, odds = r["market"], r["choice"], r["odds"]
        if void_all or field in void:
            await resolve(conn, r, "refund", r["stake"])
            continue
        if field == "contest":
            if not r["locked"]:
                if not top and (postponed or now < (closing.timestamp() if closing else r["cutoff"])):
                    continue
                if (
                    not top
                    and event.get("qualifying_status") in {"postponed", "delayed"}
                    and now < r["expires"]
                ):
                    continue
                if r["rules"] not in final:
                    people = await model.entrants(conn, key, model.Rules.model_validate_json(r["rules"]))
                    final[r["rules"]] = {p["id"]: p["odds"] for p in people}
                odds = final[r["rules"]].get(choice)
                if odds is None:
                    await resolve(conn, r, "refund", r["stake"])
                    continue
                await conn.execute("UPDATE tt_bets SET locked=1,odds=? WHERE id=?", (odds, r["id"]))
            result = top
        else:
            result = actual.get(field)
        if result is None and not (field == "first_retirement_driver" and winners):
            expiry = r["expires"]
            if race:
                expiry = max(
                    expiry, race.timestamp() + model.Rules.model_validate_json(r["rules"]).refund_hours * 3600
                )
            if now >= expiry and not postponed:
                await resolve(conn, r, "refund", r["stake"])
            continue
        won = choice in winners if field == "first_retirement_driver" else str(result) == choice
        await resolve(conn, r, "won" if won else "lost", r["stake"] * odds // 100 if won else 0)


async def tick():
    # Keep cancellation, closing and payout recovery running even if new bets are disabled.
    pending = await db.conn.execute_fetchall(
        "SELECT DISTINCT season,round FROM tt_bets WHERE status='pending'"
    )
    for season in {r[0] for r in pending}:
        schedule = await get_season_schedule_short_async(season) or []
        events = {int(e["round"]): e for e in schedule if e.get("round")}
        for year, rnd in pending:
            if year == season:
                async with db.transaction() as conn:
                    await settle(conn, year, rnd, event=events.get(rnd))
    rules, version = await model.config(db.conn)
    if enabled("coins") and rules.enabled and any(k != "contest" for k in rules.markets):
        context = await get_prediction_context(datetime.now(UTC))
        if context["is_open"] and not context.get("bets_closed"):
            await model.refresh(context, rules, version)
