import asyncio

import pytest
from fastapi import HTTPException

from app.services import support as desk
from app.services.hub import one

pytestmark = pytest.mark.asyncio


async def users(db):
    async with db.transaction() as conn:
        await conn.executemany(
            "INSERT INTO users(id,telegram_id,role) VALUES(?,?,?)",
            [(i, 900 + i, "admin" if i in (3, 4) else "user") for i in range(1, 13)],
        )


async def test_ticket_permissions_conflict_closure(db_session):
    await users(db_session)
    tid = await desk.submit(1, "one", body="Issue", category="data")
    assert tid == await desk.submit(1, "one", body="Issue", category="data")
    for operation in (
        desk.thread(2, tid),
        desk.inbox(2, True),
        desk.submit(2, "two", tid=tid, body="bad"),
        desk.submit(1, "close", tid=tid, action="close"),
    ):
        with pytest.raises(HTTPException):
            await operation
    assert (await desk.inbox(3, True))["items"][0]["unread"] == 1
    results = await asyncio.gather(
        *(desk.submit(uid, "reply", tid=tid, body="ok", staff=True, revision=1) for uid in (3, 4)),
        return_exceptions=True,
    )
    assert results.count(tid) == 1
    agent = 3 + results.index(tid)
    assert "assigned" not in (await desk.thread(1, tid))["ticket"]
    await desk.submit(agent, "close", staff=True, tid=tid, action="close", revision=2)
    with pytest.raises(HTTPException):
        await desk.submit(1, "late", tid=tid, body="no")
    await db_session.init_tables()
    assert len((await desk.thread(1, tid))["posts"]) == 3


async def test_support_http(api_client):
    response = await api_client.post(
        "/api/hub/tickets", json={"body": "issue", "category": "bug", "nonce": "abcdefgh"}
    )
    assert response.status_code == 200
    url = "/api/hub/tickets/" + str(response.json()["id"])
    assert (await api_client.get(url)).json()["posts"][0]["body"] == "issue"
    assert (await api_client.get(url + "?staff=true")).status_code == 403


async def test_attachment():
    with pytest.raises(HTTPException):
        desk.attachment(b"not an image")
    with pytest.raises(HTTPException):
        desk.attachment(b"a" * (desk.MAX_SIZE + 1))


async def test_fan_resume_and_skip(api_client):
    url = "/api/hub/fan"
    assert (await api_client.get(url)).json()["first"]
    assert (await api_client.patch(url, json={"step": 2})).json()["step"] == 2
    assert (await api_client.patch(url, json={"avatar": {"bad": "key"}})).status_code == 422
    await api_client.patch(url, json={"nickname": "Driver", "finish": "skipped"})
    result = (await api_client.get(url)).json()
    assert not result["first"] and result["nickname"] == "Driver"


def picks():
    return {
        "pole_driver": "NOR",
        "winner_driver": "LEC",
        "second_driver": "HAM",
        "third_driver": "VER",
        "fourth_driver": "RUS",
        "fifth_driver": "ALO",
        "fastest_lap_driver": "VER",
        "first_retirement_driver": "SAI",
        "safety_car": True,
    }


@pytest.mark.parametrize("first_loses", [True, False])
async def test_settlement(db_session, first_loses):
    from app.services import coins
    from app.services import prediction_service as service

    await users(db_session)
    conn = db_session.conn
    for uid in range(1, 13):
        await service.save_prediction_profile(uid, f"Racer {uid:02d}")
        await service.save_user_prediction(
            uid, 2031, 2, picks() | {"safety_car": not (first_loses and uid == 1)}
        )

    async def score(answers):
        await service.score_prediction_round(2031, 2, "GP", answers)
        return [(await coins.balance(conn, i))["balance"] for i in range(1, 13)]

    expected = [25, 18, 15, 12, 10, 8, 6, 4, 2, 1]
    expected = [0, *expected, 0] if first_loses else [26, *expected[1:], 0, 0]
    assert await score(picks()) == expected
    total = (await one(conn, "SELECT count(*) FROM tt_ledger"))[0]
    assert await score(picks()) == expected
    assert (await one(conn, "SELECT count(*) FROM tt_ledger"))[0] == total
    await service.save_prediction_profile(12, "AAA")
    assert await score(picks()) == expected
    await service.save_prediction_profile(12, "Racer 12")
    if first_loses:
        assert (await score(picks() | {"safety_car": False}))[0] == 26
        assert await score(picks()) == expected


async def test_noop_changes_and_immutable_ledger(db_session):
    import psycopg

    from app.services import coins
    from app.services import prediction_service as service

    await users(db_session)
    for uid in (1, 2):
        await service.save_prediction_profile(uid, "Racer " + str(uid))
    for uid in (1, 2, 1):
        await service.save_user_prediction(uid, 2031, 1, picks())

    async def order():
        return [
            r[0]
            for r in await db_session.conn.execute_fetchall(
                "SELECT user_id FROM tt_submissions ORDER BY changed,seq"
            )
        ]

    assert await order() == [1, 2]
    await service.save_user_prediction(1, 2031, 1, picks() | {"safety_car": False})
    assert await order() == [2, 1]
    await service.score_prediction_round(2031, 1, "GP", picks())
    assert (await coins.balance(db_session.conn, 2))["balance"] == 26
    with pytest.raises(psycopg.IntegrityError):
        async with db_session.transaction() as conn:
            await conn.execute("DELETE FROM tt_ledger")

    with pytest.raises(psycopg.IntegrityError):
        async with db_session.transaction() as conn:
            await conn.execute("INSERT INTO tt_ledger SELECT * FROM tt_ledger ON CONFLICT (id) DO UPDATE SET amount=0")


async def test_concurrent_shop(db_session):
    from app.services import coins, shop

    await users(db_session)
    async with db_session.transaction() as conn:
        await coins.reward(conn, 1, "onboarding", "guide")

    async def buy(i):
        await shop.change(1, 1, "buy", 1, str(i))

    await asyncio.gather(*(buy(i) for i in range(10)))
    assert (await shop.catalog(1))["balance"] == 0
    assert (await one(db_session.conn, "SELECT count(*) FROM tt_ledger WHERE kind='purchase'"))[0] == 1
    await shop.change(1, 1, "equip", 1, "x")
    assert (await shop.catalog(1))["items"][0]["equipped"]
    with pytest.raises(HTTPException):
        await shop.change(2, 1, "equip", 1, "x")
    with pytest.raises(HTTPException):
        await shop.change(1, 2, "buy", 1, "y")
    async with db_session.transaction() as conn:
        await coins.post(conn, 1, "gp", "test", -10, "correction", correction=True)
        assert await coins.balance(conn, 1) == {"balance": 0, "debt": 10}
        await coins.post(conn, 1, "gp", "test", 12, "prize")
        assert await coins.balance(conn, 1) == {"balance": 2, "debt": 0}


async def test_game_proof_and_limits(db_session):
    from app.db import save_reaction_score, start_game_attempt, upsert_reaction_profile
    from app.services import coins

    await users(db_session)
    await upsert_reaction_profile(901, "Racer", True)
    for _ in range(2):
        token = await start_game_attempt(901, "reaction")
        async with db_session.transaction() as conn:
            await conn.execute("UPDATE game_attempts SET started=started-5")
        assert await save_reaction_score(901, 180, token)
        assert not await save_reaction_score(901, 180, token)
    assert (await coins.balance(db_session.conn, 1))["balance"] == 1


async def test_real_web_and_signed_telegram_sessions(db_session, monkeypatch):
    import base64
    import hmac
    import io
    import json
    import time
    from urllib.parse import urlencode

    import httpx
    from PIL import Image

    from app.api import auth_api
    from app.api.miniapp_api import web_app
    from app.config import get_settings
    from app.emailer import MockMailer
    from app.services.auth_service import AuthService

    mailer = MockMailer()
    auth = AuthService(db_session, mailer, pepper="qa-auth")
    monkeypatch.setattr(auth_api, "get_auth_service", lambda: auth)
    email = "ticket@example.test"
    await auth.register(email, "MyPassword-2026-Secure")
    session = await auth.verify_email(email, mailer.messages[-1]["code"])
    payload = {"category": "account", "body": "Hello", "nonce": "unique-id"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web_app), base_url="http://test/api/hub/"
    ) as client:
        assert (await client.get("wallet")).status_code == 401
        client.cookies.set("turbotears_session", session.token)
        assert (await client.post("tickets", json=payload)).status_code == 403
        client.headers["X-CSRF-Token"] = session.csrf_token
        a = await client.post("tickets", json=payload)
        assert a.status_code == 200
        assert (await client.get("catalog")).status_code == 403
        client.cookies.clear()
        client.headers.clear()
        fields = {
            "auth_date": str(int(time.time())),
            "user": json.dumps({"id": 89198, "first_name": "Tester", "is_bot": False}),
        }
        secret = hmac.digest(b"WebAppData", get_settings().bot.token.encode(), "sha256")
        data = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        signature = hmac.digest(secret, data.encode(), "sha256").hex()
        client.headers["X-Telegram-Init-Data"] = urlencode(dict(fields, hash=signature))
        image = io.BytesIO()
        Image.new("RGB", (16, 16)).save(image, "PNG")
        b = await client.post(
            "tickets", json={**payload, "image": base64.b64encode(image.getvalue()).decode()}
        )
        assert b.status_code == 200
        assert b.json()["id"] != a.json()["id"]
        assert (await client.get("tickets/" + str(a.json()["id"]))).status_code == 404
        url = "tickets/" + str(b.json()["id"])
        thread = (await client.get(url)).json()
        assert thread["posts"][0]["file"]
        assert (await client.get(url + "/" + str(thread["posts"][0]["id"]))).json()["type"] == "image/jpeg"


async def test_sprint_closed_first_must_have_sprint(db_session):
    from app.services import coins
    from app.services import prediction_service as service

    await users(db_session)
    for uid in (1, 2):
        await service.save_prediction_profile(uid, f"Racer {uid}")
        await service.save_user_prediction(
            uid,
            2032,
            3,
            picks() | {"sprint_pole_driver": "NOR", "sprint_winner_driver": "LEC"},
            require_sprint=True,
            sprint_deadline_utc="2001-01-01T00:00:00Z" if uid == 1 else "2099-01-01T00:00:00Z",
        )
    await service.score_prediction_round(2032, 3, "GP", picks())
    details = await coins.round_details(db_session.conn, 2032, 3, 2)
    assert details["first"] == "Racer 2"


async def test_rewards_nonretroactive_and_resumable(db_session, monkeypatch):
    from app.services import coins
    from app.services import prediction_service as service

    await users(db_session)
    await service.save_prediction_profile(1, "Existing")
    monkeypatch.setenv("TT_COINS", "0")
    await service.save_user_prediction(1, 2033, 1, picks())
    await service.score_prediction_round(2033, 1, "GP", picks())
    monkeypatch.setenv("TT_COINS", "1")
    await db_session.init_tables()
    await service.score_prediction_round(2033, 1, "GP", picks())
    assert await coins.round_details(db_session.conn, 2033, 1, 1) is None
    assert (await coins.balance(db_session.conn, 1))["balance"] == 0


async def test_admin_policy_history_and_purchase_reversal(api_client, app_with_overrides):
    from app.api.admin_api import AdminContext, require_admin_session
    from app.db import get_or_create_user

    uid = await get_or_create_user(999888)
    app_with_overrides.dependency_overrides[require_admin_session] = lambda: AdminContext(
        id=uid, role="superadmin"
    )
    rules = (await api_client.get("/api/hub/rules")).json()
    updated = {**rules, "onboarding": 17}
    assert (await api_client.patch("/api/hub/rules", json=updated)).status_code == 200
    assert (await api_client.patch("/api/hub/rules", json=updated)).status_code == 409
    url = "/api/hub/fan"
    assert (await api_client.patch(url, json={"finish": "completed"})).status_code == 409
    for step in (2, 3, 4):
        assert (await api_client.patch(url, json={"step": step})).status_code == 200
    for _ in range(2):
        await api_client.patch(url, json={"finish": "completed"})
    wallet = "/api/hub/wallet"
    assert (await api_client.get(wallet)).json()["balance"] == 17
    shop = "/api/hub/shop"
    item = (await api_client.get(shop)).json()["items"][0]
    purchase = {"item": item["id"], "nonce": "purchase-01", "action": "buy", "version": item["version"]}
    assert (await api_client.post(shop, json={**purchase, "amount": 999})).json()["balance"] == 7
    row = (await api_client.get(wallet)).json()["history"][0]
    for changed in (True, False):
        assert (
            await api_client.post(
                "/api/hub/reverse", json={"transaction": row["id"], "reason": "test cancellation"}
            )
        ).json()["changed"] == changed
    assert (await api_client.get(wallet)).json()["balance"] == 17
    assert not (await api_client.get(shop)).json()["items"][0]["owned"]


async def test_privacy_of_stage_answers(api_client, db_session):
    from app.db import get_or_create_user
    from app.services import prediction_service as service

    uid = await get_or_create_user(90000)
    await service.save_prediction_profile(uid, "Private")
    await service.save_user_prediction(uid, 2032, 1, picks())
    url = f"/api/predictions/shared/{uid}/2032/1"
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO fan_preferences(user_id,publish_results) VALUES(?,1)", (uid,))
    assert (await api_client.get(url)).status_code == 404
    await service.score_prediction_round(2032, 1, "GP", picks())
    assert (await api_client.get(url)).status_code == 200
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE fan_preferences SET publish_results=0")
    assert (await api_client.get(url)).status_code == 404


async def test_reopening_existing_database_preserves_scores_and_inventory(db_session):
    from app.services import prediction_service as service
    await users(db_session)
    await service.save_prediction_profile(1, "Pilot")
    await service.save_user_prediction(1, 2030, 7, picks())
    await service.score_prediction_round(2030, 7, "Race", picks())
    before = await service.get_user_prediction(1, 2030, 7)
    assert before["points"] > 0
    count = await one(db_session.conn, "SELECT COUNT(*) FROM tt_items")
    for _ in range(2):
        await db_session.init_tables()
        assert await service.get_user_prediction(1, 2030, 7) == before
        assert await one(db_session.conn, "SELECT COUNT(*) FROM tt_items") == count


async def test_streak_and_rolling_back_duplicate_events(db_session):
    from app.services import prediction_service as service

    await users(db_session)
    await service.save_prediction_profile(1, "Driver")
    for n in range(1, 7):
        await service.save_user_prediction(1, 2033, n, picks())
        await service.score_prediction_round(2033, n, "GP", picks())
        await service.score_prediction_round(2033, n, "GP", picks())
    rows = await db_session.conn.execute_fetchall(
        "SELECT amount,reference FROM tt_ledger WHERE kind='streak'"
    )
    assert [tuple(r) for r in rows] == [(5, "2033/5")]
    board = await service.get_prediction_leaderboard(2033)
    assert board["entries"][0]["history"][-1]["bonus"] == 1
    assert board["rounds"][-1]["rewards"]["places"][0] == 25


async def test_moderator_search_and_attachment_scope(db_session, monkeypatch):
    import io

    from PIL import Image

    await users(db_session)
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE users SET display_name='Формула' WHERE id=1")
    buf = io.BytesIO()
    Image.new("RGB", (14, 16)).save(buf, format="PNG")
    jpeg = desk.attachment(buf.getvalue())
    tid = await desk.submit(1, "upload", category="bug", image=jpeg)
    monkeypatch.setenv("TT_MODERATOR_IDS", "5")
    assert (await desk.inbox(5, True, q="формул"))["items"][0]["id"] == tid
    pid = (await desk.thread(5, tid, True))["posts"][0]["id"]
    assert await desk.media(5, tid, pid, True) == jpeg
    with pytest.raises(HTTPException):
        await desk.media(2, tid, pid)
    monkeypatch.setenv("TT_MODERATOR_IDS", "")
    with pytest.raises(HTTPException):
        await desk.media(5, tid, pid, True)


async def test_collection_repeat_and_equipment_visibility(db_session):
    from app.migrations.collections import OPENING_COLLECTION, install
    from app.services import coins, shop

    await users(db_session)
    conn = db_session.conn
    items = (await shop.catalog(1))["items"]
    assert len(items) == 7 + len(OPENING_COLLECTION)
    assert max(i["price"] for i in items if i["category"] in {"theme", "livery"}) < min(
        i["price"] for i in items if i["category"] == "highlight"
    )
    async with db_session.transaction() as tx:
        await tx.execute("UPDATE tt_items SET price=99 WHERE id=1")
        await install(tx)
        await coins.post(tx, 1, "event", "test", 1000, "test")
    assert len((await shop.catalog(1))["items"]) == len(items)
    assert (await one(conn, "SELECT price FROM tt_items WHERE id=1"))[0] == 99
    people = {1: {"supporter": False, "tier": 0}, 2: {}}
    for category in ("theme", "livery", "helmet", "suit", "highlight"):
        i = next(i for i in items if i["category"] == category)
        await shop.change(1, i["id"], "buy", 1, category)
        await shop.change(1, i["id"], "equip", 1, category)
    await shop.decorate(conn, people)
    assert people[2] == {}
    assert set(people[1]["cosmetics"]) == {"helmet", "suit", "highlight"}
    assert not people[1]["supporter"] and people[1]["tier"] == 0
    assert set(await shop.personal(conn, 1)) == {"theme", "livery"}
    assert await shop.personal(conn, 2) == {}
    themes = [i for i in items if i["category"] == "theme"]
    await shop.change(1, themes[1]["id"], "buy", 1, "second")
    await shop.change(1, themes[1]["id"], "equip", 1, "second")
    assert (await shop.personal(conn, 1))["theme"] == themes[1]["color"]
    await shop.change(1, themes[1]["id"], "remove", 1, "second")
    assert "theme" not in await shop.personal(conn, 1)


async def test_ticket_photo_from_bot_and_admin_reply_on_site(db_session, api_client, app_with_overrides):
    import base64
    import io
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from PIL import Image
    from app.api.auth_api import require_hybrid_user_id
    from app.db import get_or_create_user
    from app.handlers import tickets

    user = await get_or_create_user(999888)
    admin = await get_or_create_user(999889)
    other = await get_or_create_user(999890)
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE users SET role='admin' WHERE id=?", (admin,))
    photo = io.BytesIO()
    Image.new("RGB", (18, 19)).save(photo, format="PNG")
    photo.seek(0)
    message = SimpleNamespace(
        text=None, caption="QA photo", photo=[SimpleNamespace(file_size=len(photo.getvalue()))],
        bot=SimpleNamespace(download=AsyncMock(return_value=photo)), reply=AsyncMock(),
        chat=SimpleNamespace(id=999888), message_id=15, answer=AsyncMock(),
    )
    route = dict(uid=user, staff=0, ticket=0, action="post", category="bug", revision=0)
    message.bot.download.side_effect = [io.BytesIO(), photo]
    await tickets.reply(message, route)
    message.reply.assert_not_called()
    assert "вложение" in message.answer.call_args.args[0]
    await tickets.reply(message, route)
    confirm = message.reply.call_args.kwargs["reply_markup"].inline_keyboard[0][0]
    await tickets.dispatch(message, user, ["confirm", confirm.callback_data.split(":")[-1]], "qa-confirm")
    root = "/api/hub/tickets"
    overrides = app_with_overrides.dependency_overrides
    overrides[require_hybrid_user_id] = lambda: user
    tid = (await api_client.get(root)).json()["items"][0]["id"]
    url = f"{root}/{tid}"
    first = (await api_client.get(url)).json()["posts"][0]
    image = f"{url}/{first['id']}"
    expected = desk.attachment(photo.getvalue())
    assert base64.b64decode((await api_client.get(image)).json()["data"]) == expected
    overrides[require_hybrid_user_id] = lambda: other
    assert (await api_client.get(image)).status_code == 404
    assert (await api_client.get(url + "?staff=true")).status_code == 403
    overrides[require_hybrid_user_id] = lambda: admin
    assert (await api_client.get(image + "?staff=true")).status_code == 200
    revision = (await api_client.get(url + "?staff=true")).json()["ticket"]["revision"]
    reply = dict(tid=tid, staff=True, nonce="qa-reply", revision=revision, body="Received")
    for _ in range(2):
        assert (await api_client.post(root, json=reply)).status_code == 200
    overrides[require_hybrid_user_id] = lambda: user
    posts = (await api_client.get(url)).json()["posts"]
    assert [p["body"] for p in posts] == ["QA photo", "Received"]
