import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from app.api import miniapp_api as api
from app.db import db, get_or_create_user
from app.services import coins
from app.services import prediction_bets as bets
from app.services import prediction_odds as model
from app.services import prediction_service as pred
from app.services.hub import one
from tests.test_prediction_analytics import sample
from tests.test_predictions import DRIVERS, prediction_payload

URL = "/api/predictions/current"
KEY = 2032, 1
PRICES = {
    "winner_driver": {"VER": 250},
    "second_driver": {"NOR": 351},
    "safety_car": {"1": 170, "0": 206},
    "first_retirement_driver": {"SAI": 515},
}
WAGER = {"winner_driver": {"choice": "VER", "odds": 250, "stake": 10}}


async def setup(monkeypatch, telegram=999888):
    uid = await get_or_create_user(telegram)
    now = datetime.now(UTC)
    ctx = {
        "season": KEY[0],
        "round": KEY[1],
        "is_open": True,
        "status": "ok",
        "event_name": "Demo",
        "deadline_utc": (now + timedelta(days=1)).isoformat(),
        "has_sprint": False,
        "race_start_utc": (now + timedelta(days=2)).isoformat(),
    }
    for module in (api, pred):
        monkeypatch.setattr(module, "get_prediction_context", AsyncMock(return_value=ctx))
        monkeypatch.setattr(
            module,
            "get_prediction_drivers",
            AsyncMock(return_value=[{"name": k, "code": k} for k in DRIVERS]),
        )
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO tt_odds VALUES(?,?,?,1,?)", (*KEY, int(time.time()), json.dumps(PRICES))
        )
        await coins.post(conn, uid, "game", "test", 50, "test")
    await pred.save_prediction_profile(uid, "QA")
    return (
        uid,
        ctx,
        prediction_payload()
        | {"season": KEY[0], "round": 1, "draft_version": 0, "bet_version": 1, "bets": WAGER},
    )


async def test_fixed_prices_atomic_debit_and_corrections(api_client, monkeypatch):
    uid, _ctx, payload = await setup(monkeypatch)
    book = (await api_client.get(URL)).json()["betting"]
    assert book["prices"] == PRICES
    for change in [{"odds": 1200}, {"choice": "NOR"}, {"stake": 0}, {"stake": -1}, {"stake": True}]:
        fake = {"winner_driver": WAGER["winner_driver"] | change}
        assert (await api_client.post(URL, json=payload | {"bets": fake})).status_code in {409, 422}
    extra = {"second_driver": {"choice": "NOR", "odds": 351, "stake": 45}}
    assert (await api_client.post(URL, json=payload | {"bets": WAGER | extra})).status_code == 409
    assert not await pred.get_user_prediction(uid, *KEY)
    assert (await coins.balance(db.conn, uid))["balance"] == 50
    responses = await asyncio.gather(*(api_client.post(URL, json=payload) for _ in range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert (await coins.balance(db.conn, uid))["balance"] == 40
    changed = prediction_payload() | {"winner_driver": "RUS"}
    assert (await api_client.post(URL, json=changed)).status_code == 409
    async with db.transaction() as conn:
        await conn.execute("UPDATE tt_odds SET prices='{}'")
    for answers, paid in [
        (prediction_payload(), 25),
        (prediction_payload(), 25),
        (changed, 0),
        (prediction_payload(), 25),
    ]:
        await pred.score_prediction_round(*KEY, "Test", answers)
        assert (await bets.tickets(db.conn, uid, KEY))["winner_driver"]["paid"] == paid
    review = (await api_client.get(f"/api/predictions/mine/{KEY[0]}/{KEY[1]}")).json()
    assert review["bets"]["winner_driver"]["paid"] == 25
    assert (await one(db.conn, "SELECT COUNT(*) FROM tt_ledger WHERE kind LIKE 'bet%'"))[0] == 4


async def test_floating_contest_close_and_void(api_client, monkeypatch):
    uid, _ctx, payload = await setup(monkeypatch)
    target = await get_or_create_user(123)
    await pred.save_prediction_profile(target, "Target")
    await pred.save_user_prediction(target, *KEY, prediction_payload())
    profile = (await api_client.get(URL)).json()["betting"]["participants"]
    assert profile == [{"id": str(target), "name": "Target", "odds": 190}]

    def request(person):
        return payload | {
            "safety_car": False,
            "bets": {**WAGER, "contest": {"choice": str(person), "stake": 10, "odds": 190}},
        }

    assert (await api_client.post(URL, json=request(uid))).status_code == 409
    assert (await api_client.post(URL, json=request(target))).status_code == 200
    third = await get_or_create_user(456)
    await pred.save_prediction_profile(third, "Third")
    await pred.save_user_prediction(third, *KEY, prediction_payload() | {"winner_driver": "RUS"})
    async with db.transaction() as conn:
        await conn.execute("UPDATE tt_bets SET cutoff=0")
        await bets.settle(conn, *KEY)
    saved = await bets.tickets(db.conn, uid, KEY)
    assert saved["contest"]["locked"] and saved["contest"]["odds"] == 285
    await pred.score_prediction_round(*KEY, "Demo", prediction_payload())
    assert (await bets.tickets(db.conn, uid, KEY))["contest"]["paid"] == 28
    async with db.transaction() as conn:
        await bets.settle(conn, *KEY, event={"is_cancelled": True})
        await bets.settle(conn, *KEY, event={"is_cancelled": True})
    assert all(
        v["paid"] == 10 and v["status"] == "refund" for v in (await bets.tickets(db.conn, uid, KEY)).values()
    )


async def test_rules_and_draft_conflicts(api_client, app_with_overrides, monkeypatch):
    from app.api.admin_api import AdminContext, require_admin_session

    uid, _ctx, payload = await setup(monkeypatch)
    path = "/api/hub/betting"
    assert (await api_client.get(path)).status_code in {401, 403}
    app_with_overrides.dependency_overrides[require_admin_session] = lambda: AdminContext(
        id=uid, role="admin"
    )
    cfg = (await api_client.get(path)).json()
    cfg["rules"]["enabled"] = False
    assert (await api_client.patch(path, json=cfg)).status_code == 200
    assert (await api_client.patch(path, json=cfg)).status_code == 409
    cfg["rules"]["rating_weights"]["wins"] = 90
    assert (await api_client.patch(path, json=cfg)).status_code == 422
    data = {"season": KEY[0], "round": 1, "version": 0, "picks": prediction_payload(), "bets": {}}
    assert (await api_client.post("/api/predictions/draft", json=data)).json() == {"version": 1}
    assert (await api_client.post("/api/predictions/draft", json=data)).status_code == 409
    assert (
        await api_client.post(URL, json=payload | {"draft_version": 1, "bet_version": 2})
    ).status_code == 409
    assert (await api_client.post(URL, json=payload | {"draft_version": 1, "bets": {}})).status_code == 200


async def test_prices_use_exact_positions_and_history(db_session, monkeypatch):
    roster, _rows, h = sample()
    inputs = {
        "roster": roster,
        "current": [],
        "news": [],
        "weather": {"rain": 0.2},
        "history": [dict(e, session=s) for s in ("race", "qualifying") for e in h],
    }
    monkeypatch.setattr(
        "app.services.prediction_analytics.prepare_forecast", AsyncMock(return_value={"inputs": inputs})
    )
    cfg = model.Rules()
    ctx = {"season": KEY[0], "round": 1}
    await model.refresh(ctx, cfg, 1)
    prices = await model.prices(db.conn, ctx, cfg, 1, time.time())
    assert prices["winner_driver"]["D0"] < prices["fifth_driver"]["D0"]
    assert prices["safety_car"] == {"1": 190, "0": 190}
    assert model.strength([], cfg) == 50
    assert model.strength([{"place": 1, "points": 35, "max_points": 36}], cfg) > 50
    assert model.price(0.4, cfg) == 238


async def test_upgrade_v12_is_idempotent(monkeypatch):
    import psycopg

    from app.migrations import ADDITIONS, BETS, DDL, LIVE_TIMING, LIVE_TELEMETRY
    from app.migrate import main
    from app.db import Database
    from app.postgres import dsn

    def restore_v12(url):
        with psycopg.connect(url) as conn:
            assert conn.execute("SELECT current_schema()").fetchone()[0].startswith("test_")
            conn.execute(DDL.removesuffix(ADDITIONS + BETS + LIVE_TIMING + LIVE_TELEMETRY))
            conn.execute("INSERT INTO schema_migrations VALUES(12,1)")
            conn.execute("INSERT INTO tt_policy(rules) VALUES('preserved')")

    monkeypatch.setattr("app.migrations.initialize_empty", restore_v12)
    # Exercise the actual preflight path, before the installed Compose command.
    probe = Database()
    try:
        await probe.init_tables()
        await probe.initialize()
    finally:
        await probe.close()
    monkeypatch.setattr("sys.argv", ["app.migrate"])
    await main()
    with psycopg.connect(dsn()) as conn:
        assert conn.execute("SELECT max(version) FROM schema_migrations").fetchone() == (12,)
        assert conn.execute("SELECT version FROM schema_additions ORDER BY version").fetchall() == [(13,), (15,), (16,)]
        assert conn.execute("SELECT rules FROM tt_policy").fetchone() == ("preserved",)
        assert conn.execute("SELECT version FROM tt_bet_config").fetchall() == [(1,)]


async def test_sprint_cutoff_and_refund_recovery(api_client, monkeypatch):
    uid, ctx, payload = await setup(monkeypatch)
    now = datetime.now(UTC)
    ctx.update(has_sprint=True, sprint_deadline_utc=(now + timedelta(hours=1)).isoformat())
    sprint = {"sprint_winner_driver": {"NOR": 200}, "sprint_pole_driver": {"VER": 310}}
    async with db.transaction() as conn:
        await conn.execute("UPDATE tt_odds SET prices=?", (json.dumps(PRICES | sprint),))
    payload.update(
        sprint_winner_driver="NOR",
        sprint_pole_driver="VER",
        bets={"sprint_winner_driver": {"choice": "NOR", "odds": 200, "stake": 7}},
    )
    assert (await api_client.post(URL, json=payload)).status_code == 200
    ctx.update(sprint_deadline_utc=(now - timedelta(hours=1)).isoformat())
    assert "sprint_pole_driver" not in (await api_client.get(URL)).json()["betting"]["prices"]
    late = {"sprint_pole_driver": {"choice": "VER", "odds": 310, "stake": 5}}
    assert (await api_client.post(URL, json=payload | {"draft_version": 1, "bets": late})).status_code == 409
    assert (await api_client.post(URL, json=payload | {"draft_version": 1, "bets": WAGER})).status_code == 200
    assert (await coins.balance(db.conn, uid))["balance"] == 33
    monkeypatch.setattr(bets, "get_prediction_context", AsyncMock(return_value={"is_open": False}))
    fetch = AsyncMock(return_value=[{"round": 1, "sprint_status": "cancelled"}])
    monkeypatch.setattr(bets, "get_season_schedule_short_async", fetch)
    await bets.tick()
    assert (await coins.balance(db.conn, uid))["balance"] == 40
    async with db.transaction() as conn:
        await conn.execute("UPDATE tt_bets SET expires=0")
    fetch.return_value = []
    await bets.tick()
    await bets.tick()
    assert (await coins.balance(db.conn, uid))["balance"] == 50


async def test_rating_uses_past_scores_only_and_favors_stronger_player(api_client, monkeypatch):
    uid, _ctx, _ = await setup(monkeypatch)
    target = await get_or_create_user(123)
    await pred.save_prediction_profile(target, "Target")
    for season in [2031, 2032]:
        for who in [uid, target]:
            await pred.save_user_prediction(
                who, season, 1, prediction_payload() | {"safety_car": who == target}
            )
    await pred.score_prediction_round(2031, 1, "Past", prediction_payload())
    previous = await model.entrants(db.conn, KEY, model.Rules())
    assert previous[0]["id"] == str(target)
    assert previous[0]["odds"] < previous[1]["odds"]
    await pred.score_prediction_round(*KEY, "Current", prediction_payload() | {"safety_car": False})
    assert await model.entrants(db.conn, KEY, model.Rules()) == previous
    assert all(r["odds"] == 190 for r in await model.entrants(db.conn, KEY, model.Rules(rating_seasons=1)))
