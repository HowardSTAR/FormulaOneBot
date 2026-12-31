"""All mutations run on the caller's BEGIN IMMEDIATE connection."""

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException

from app.services.hub import enabled, one


async def policy(conn):
    return json.loads((await one(conn, "SELECT rules FROM tt_policy WHERE id=1"))[0])


async def balance(conn, uid):
    row = await one(conn, "SELECT balance,debt FROM tt_wallet WHERE owner=?", (uid,))
    return dict(row) if row else {"balance": 0, "debt": 0}


async def post(conn, uid, kind, reference, amount, nonce, *, correction=False):
    if not amount:
        return False
    await conn.execute("INSERT OR IGNORE INTO tt_wallet(owner) VALUES(?)", (uid,))
    w = await one(conn, "SELECT * FROM tt_wallet WHERE owner=?", (uid,))
    if await one(conn, "SELECT 1 FROM tt_ledger WHERE wallet=? AND nonce=?", (w["id"], nonce)):
        return False
    net = w["balance"] - w["debt"] + amount
    if net < 0 and amount < 0 and not correction:
        raise HTTPException(409, "Insufficient balance")
    funds, debt = max(0, net), max(0, -net)
    await conn.execute(
        """INSERT INTO tt_ledger(wallet,kind,reference,amount,balance,debt,nonce,created)
        VALUES(?,?,?,?,?,?,?,?)""",
        (w["id"], kind, reference, amount, funds, debt, nonce, int(time.time())),
    )
    await conn.execute("UPDATE tt_wallet SET balance=?,debt=? WHERE id=?", (funds, debt, w["id"]))
    return True


async def reward(conn, uid, kind, reference, rules=None):
    """Server events only. No public earn endpoint."""
    if not enabled("coins"):
        return False
    rules = rules or await policy(conn)
    amount = rules[kind]
    nonce = f"{kind}:{reference}"
    if kind in ("game", "daily"):
        now = datetime.now(UTC)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week = day - timedelta(days=day.weekday())
        counts = await one(
            conn,
            """SELECT coalesce(sum(CASE WHEN l.created>=? THEN amount ELSE 0 END),0) today,
            coalesce(sum(amount),0) week FROM tt_ledger l JOIN tt_wallet w ON l.wallet=w.id
            WHERE w.owner=? AND l.created>=? AND kind IN ('game','daily')""",
            (day.timestamp(), uid, week.timestamp()),
        )
        amount = min(amount, rules["daily_limit"] - counts["today"], rules["weekly_limit"] - counts["week"])
        if amount <= 0:
            return False
    return await post(conn, uid, kind, reference, amount, nonce)


async def submitted(conn, uid, season, rnd, values, sprint, title):
    # NULL policy is a permanent exclusion for pre-launch and disabled rounds.
    await conn.execute(
        "INSERT OR IGNORE INTO tt_rounds(season,round,policy) VALUES(?,?,?)",
        (season, rnd, "{}" if enabled("coins") else None),
    )
    stage = await one(conn, "SELECT * FROM tt_rounds WHERE season=? AND round=?", (season, rnd))
    if not stage["policy"] or stage["revision"]:
        return
    if title is None:
        row = await one(
            conn,
            "SELECT championship_json FROM race_predictions WHERE season=? AND round=? AND user_id=?",
            (season, rnd, uid),
        )
        title = json.loads(row[0] or "null")
    fingerprint = hashlib.sha256(json.dumps([values, title or {}], sort_keys=True).encode()).hexdigest()
    old = await one(
        conn,
        "SELECT fingerprint FROM tt_submissions WHERE season=? AND round=? AND user_id=?",
        (season, rnd, uid),
    )
    if old and old[0] == fingerprint:
        return
    await conn.execute("DELETE FROM tt_submissions WHERE season=? AND round=? AND user_id=?", (season, rnd, uid))
    await conn.execute(
        """INSERT INTO tt_submissions(season,round,user_id,changed,fingerprint,complete)
        VALUES(?,?,?,?,?,?)""",
        (
            season,
            rnd,
            uid,
            time.time_ns(),
            fingerprint,
            all(v is not None for v in values[0 if sprint else 2 :]),
        ),
    )


async def settle(conn, season, rnd):
    from app.services.prediction_service import stage_top

    if not await one(conn, "SELECT 1 WHERE to_regclass('tt_rounds') IS NOT NULL"):
        return
    from app.services.prediction_bets import settle as settle_bets
    await _settle_awards(conn, season, rnd, stage_top)
    await settle_bets(conn, season, rnd)


async def _settle_awards(conn, season, rnd, stage_top):
    key = (season, rnd)
    stage = await one(conn, "SELECT * FROM tt_rounds WHERE season=? AND round=?", key)
    if not stage or not stage["policy"] or not enabled("coins"):
        return
    if not await one(
        conn,
        "SELECT 1 FROM prediction_round_results WHERE season=? AND round=? AND winner_driver IS NOT NULL",
        key,
    ):
        return
    # A renamed participant must not move money when the same results are imported again.
    scores = await conn.execute_fetchall(
        "SELECT user_id,points FROM race_predictions WHERE season=? AND round=? AND points IS NOT NULL ORDER BY user_id",
        key,
    )
    fingerprint = hashlib.sha256(json.dumps([tuple(row) for row in scores]).encode()).hexdigest()
    if stage["scores_hash"] == fingerprint:
        return
    await conn.execute("UPDATE tt_rounds SET scores_hash=? WHERE season=? AND round=?", (fingerprint, *key))
    rules = json.loads(stage["policy"]) or await policy(conn)
    previous = {
        r["user_id"]: (r["place"], r["prize"], r["bonus"])
        for r in await conn.execute_fetchall("SELECT * FROM tt_awards WHERE season=? AND round=?", key)
    }
    first = await one(
        conn,
        """SELECT user_id FROM tt_submissions WHERE season=? AND round=? AND complete=1
            ORDER BY changed,seq LIMIT 1""",
        key,
    )
    result = {
        r["user_id"]: (
            place,
            rules["places"][place - 1],
            rules["early"] if first and first[0] == r["user_id"] else 0,
        )
        for place, r in enumerate(await stage_top(conn, season, rnd, len(rules["places"])), 1)
    }
    if stage["revision"] and result == previous:
        return
    revision = stage["revision"] + 1
    ref = f"{season}/{rnd}"
    for uid in previous.keys() | result.keys():
        old = previous.get(uid, (0, 0, 0))
        new = result.get(uid, (0, 0, 0))
        for i, kind in ((1, "gp"), (2, "early")):
            await post(conn, uid, kind, ref, new[i] - old[i], f"{kind}:{ref}:{revision}", correction=True)
    await conn.execute("DELETE FROM tt_awards WHERE season=? AND round=?", key)
    await conn.executemany(
        "INSERT INTO tt_awards VALUES(?,?,?,?,?,?)", [(*key, uid, *award) for uid, award in result.items()]
    )
    await conn.execute(
        "UPDATE tt_rounds SET revision=?,policy=? WHERE season=? AND round=?",
        (revision, json.dumps(rules), *key),
    )
    if revision == 1 and rules["streak"]:
        # Split consecutive scored participations into disjoint runs of N.
        rows = await conn.execute_fetchall(
            """SELECT p.user_id,p.round FROM race_predictions p JOIN tt_rounds t USING(season,round)
              WHERE p.season=? AND t.revision>0 AND p.points IS NOT NULL ORDER BY p.user_id,p.round""",
            (season,),
        )
        runs = {}
        for uid, n in rows:
            last, count = runs.get(uid, (None, 0))
            count = count + 1 if last == n - 1 else 1
            runs[uid] = (n, count)
            if n == rnd and count % rules["rounds"] == 0:
                await reward(conn, uid, "streak", f"{season}/{n}", rules)


async def round_details(conn, season, rnd, uid):
    if not enabled("coins") or not await one(conn, "SELECT 1 WHERE to_regclass('tt_rounds') IS NOT NULL"):
        return None
    row = await one(conn, "SELECT policy,revision FROM tt_rounds WHERE season=? AND round=?", (season, rnd))
    if not row or not row["revision"]:
        return None
    bonus = await one(
        conn,
        """SELECT p.display_name FROM tt_awards a JOIN prediction_profiles p USING(user_id)
        WHERE season=? AND round=? AND bonus>0""",
        (season, rnd),
    )
    own = await one(
        conn,
        "SELECT prize+bonus,place FROM tt_awards WHERE season=? AND round=? AND user_id=?",
        (season, rnd, uid),
    )
    return {
        "amount": own[0] if own else 0,
        "place": own[1] if own else None,
        "first": bonus[0] if bonus else None,
        "rules": json.loads(row["policy"]),
    }


async def game_reward(conn, telegram_id, variant, proof):
    if not enabled("games") or not enabled("coins"):
        return
    user = await one(
        conn, "SELECT id FROM users WHERE telegram_id=? AND archived_at IS NULL", (telegram_id,)
    )
    if user:
        digest = hashlib.sha256(proof.encode()).hexdigest()
        await reward(conn, user[0], "game", f"{variant}/{digest}")


async def receipt(conn, uid):
    if not enabled("coins"):
        return None
    row = await one(
        conn,
        """SELECT l.id,l.amount,l.balance,l.kind FROM tt_ledger l JOIN tt_wallet w ON w.id=l.wallet
        WHERE w.owner=? AND l.created>? ORDER BY l.id DESC LIMIT 1""",
        (uid, int(time.time()) - 86400),
    )
    return dict(row) if row and row["amount"] > 0 else None
