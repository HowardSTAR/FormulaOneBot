"""HTTP integration test for the FastAPI authentication surface."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import HTTPException, Request

from app.api import auth_api
from app.api.miniapp_api import web_app
from app.db import Database
from app.emailer import MockMailer
from app.services.account_link_service import AccountLinkService
from app.services.auth_service import AuthService


@pytest.mark.asyncio
async def test_email_account_rates_race_without_telegram_and_keeps_votes_private(db_session, monkeypatch, completed_rounds):
    """Real website login can rate without Telegram; CSRF and account isolation remain enforced."""
    mailer = MockMailer()
    auth = AuthService(db_session, mailer, pepper="test-pepper-with-enough-entropy")
    monkeypatch.setattr(auth_api, "get_auth_service", lambda: auth)
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")
    transport = httpx.ASGITransport(app=web_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        password = "Race-Rating-2026-Secure"
        registered = await client.post("/api/auth/register", json={"email": "rating@example.com", "password": password, "display_name": "Race Fan"})
        assert registered.status_code == 202
        verified = await client.post("/api/auth/verify-email", json={"email": "rating@example.com", "code": str(mailer.messages[-1]["code"])})
        assert verified.status_code == 200
        assert (await client.post("/api/auth/logout", headers={"X-CSRF-Token": verified.json()["csrf_token"]})).status_code == 204
        logged_in = await client.post("/api/auth/login", json={"email": "rating@example.com", "password": password})
        assert logged_in.status_code == 200
        assert logged_in.json()["user"]["telegram_id"] is None
        headers = {"X-CSRF-Token": logged_in.json()["csrf_token"]}
        vote = {"season": 2026, "round": 18, "rating": 4}
        assert (await client.post("/api/votes/race", json=vote)).status_code == 403
        assert (await client.post("/api/votes/race", json=vote, headers=headers)).status_code == 200
        loaded = await client.get("/api/votes/me", params={"season": 2026})
        assert loaded.json() == {"race_votes": {"18": 4}, "driver_votes": {}}
        assert (await client.post("/api/votes/race", json={**vote, "rating": 5}, headers=headers)).status_code == 200
        assert (await client.get("/api/votes/me", params={"season": 2026})).json()["race_votes"] == {"18": 5}
        assert (await client.post("/api/auth/logout", headers=headers)).status_code == 204
        assert (await client.post("/api/votes/race", json=vote)).status_code == 401
        assert (await client.get("/api/votes/me", params={"season": 2026})).json()["race_votes"] == {}
        assert (await client.post("/api/auth/register", json={"email": "other-rating@example.com", "password": password, "display_name": "Other Fan"})).status_code == 202
        assert (await client.get("/api/votes/me", params={"season": 2026})).json()["race_votes"] == {}


@pytest.mark.asyncio
async def test_email_session_csrf_and_link_endpoint(temp_db_path, monkeypatch):
    database = Database(temp_db_path)
    await database.connect()
    await database.init_tables()
    mailer = MockMailer()
    auth = AuthService(database, mailer, pepper="test-pepper-with-enough-entropy")
    links = AccountLinkService(database, pepper="test-pepper-with-enough-entropy")
    monkeypatch.setattr(auth_api, "get_auth_service", lambda: auth)
    monkeypatch.setattr(auth_api, "get_link_service", lambda: links)
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "formula_test_bot")
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")

    transport = httpx.ASGITransport(app=web_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        registered = await client.post(
            "/api/auth/register",
            json={"email": "api@example.com", "password": "FormulaOne-2026-Secure", "display_name": "TurboPilot"},
        )
        assert registered.status_code == 202
        code = str(mailer.messages[-1]["code"])

        verified = await client.post(
            "/api/auth/verify-email", json={"email": "api@example.com", "code": code}
        )
        assert verified.status_code == 200
        payload = verified.json()
        assert client.cookies.get("turbotears_session")
        assert client.cookies.get("turbotears_csrf") == payload["csrf_token"]

        changed = await client.post(
            "/api/auth/password/change",
            headers={"X-CSRF-Token": payload["csrf_token"]},
            json={
                "current_password": "FormulaOne-2026-Secure",
                "new_password": "FormulaOne-2027-Changed",
                "password_confirmation": "FormulaOne-2027-Changed",
            },
        )
        assert changed.status_code == 200

        forgot = await client.post(
            "/api/auth/password/forgot", json={"email": "api@example.com"}
        )
        assert forgot.status_code == 202
        assert "reset_url" in mailer.messages[-1]

        rejected = await client.post("/api/auth/telegram/link-sessions")
        assert rejected.status_code == 403

        created = await client.post(
            "/api/auth/telegram/link-sessions",
            headers={"X-CSRF-Token": payload["csrf_token"]},
        )
        assert created.status_code == 201
        assert created.json()["deep_link"].startswith("https://t.me/formula_test_bot?start=link_")
        qr = await client.get(created.json()["qr_url"])
        assert qr.status_code == 200
        assert qr.headers["content-type"].startswith("image/svg+xml")

        logged_out = await client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": payload["csrf_token"]}
        )
        assert logged_out.status_code == 204
        assert (await client.get("/api/auth/me")).status_code == 401

    await database.close()


@pytest.mark.asyncio
async def test_account_deletion_removes_linked_personal_data(temp_db_path, monkeypatch):
    """Authenticated deletion removes the account and Telegram-keyed personal records."""
    database = Database(temp_db_path)
    await database.connect()
    await database.init_tables()
    mailer = MockMailer()
    auth = AuthService(database, mailer, pepper="test-pepper-with-enough-entropy")
    monkeypatch.setattr(auth_api, "get_auth_service", lambda: auth)
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")

    transport = httpx.ASGITransport(app=web_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post(
            "/api/auth/register",
            json={"email": "delete@example.com", "password": "TurboTears-2026-Secure", "display_name": "TurboPilot"},
        )
        verified = await client.post(
            "/api/auth/verify-email",
            json={"email": "delete@example.com", "code": str(mailer.messages[-1]["code"])},
        )
        assert verified.status_code == 200
        payload = verified.json()
        user_id = int(payload["user"]["id"])
        telegram_id = 99887766

        await database.conn.execute(
            "UPDATE users SET telegram_id = ?, display_name = ?, telegram_username = ? WHERE id = ?",
            (telegram_id, "Delete Me", "delete_me", user_id),
        )
        await database.conn.execute(
            "INSERT INTO favorite_drivers(user_id, driver_code) VALUES (?, 'NOR')",
            (user_id,),
        )
        await database.conn.execute(
            "INSERT INTO event_reminder_sent(telegram_id, season, round, is_quali, notify_before_min) VALUES (?, 2026, 1, 0, 60)",
            (telegram_id,),
        )
        await database.conn.execute(
            "INSERT INTO reaction_leaderboard_profiles(telegram_id, display_name) VALUES (?, 'Delete Me')",
            (telegram_id,),
        )
        await database.conn.execute(
            "INSERT INTO reaction_leaderboard_scores(telegram_id, time_ms) VALUES (?, 250)",
            (telegram_id,),
        )
        await database.conn.execute(
            "INSERT INTO reflex_grid_scores(telegram_id, mode, difficulty, score, time_ms) VALUES (?, 'timed', 'easy', 10, 1000)",
            (telegram_id,),
        )
        await database.conn.execute("INSERT INTO site_visits(visitor_id,user_id,path,bucket) VALUES ('browser',?,'/',1)", (user_id,))
        await database.conn.execute("INSERT INTO telegram_delivery_batches VALUES ('delete-test','test',NULL,9999999999,0)")
        await database.conn.execute("INSERT INTO telegram_deliveries(event_key,telegram_id,timezone,updated) VALUES ('delete-test',?,'UTC',0)", (telegram_id,))
        await database.conn.execute("INSERT INTO delivery_progress VALUES ('delete-test',?,1)", (telegram_id,))
        await database.conn.execute("INSERT INTO bot_reply_buttons VALUES (?,'test','test')", (str(telegram_id),))
        await database.conn.commit()

        rejected = await client.request(
            "DELETE",
            "/api/auth/account",
            headers={"X-CSRF-Token": payload["csrf_token"]},
            json={"confirmation": "DELETE", "current_password": "Wrong-Password-2026"},
        )
        assert rejected.status_code == 401

        deleted = await client.request(
            "DELETE",
            "/api/auth/account",
            headers={"X-CSRF-Token": payload["csrf_token"]},
            json={"confirmation": "DELETE", "current_password": "TurboTears-2026-Secure"},
        )
        assert deleted.status_code == 204
        assert client.cookies.get("turbotears_session") is None
        assert (await client.get("/api/auth/me")).status_code == 401

        for table, column, value in (
            ("users", "id", user_id),
            ("favorite_drivers", "user_id", user_id),
            ("event_reminder_sent", "telegram_id", telegram_id),
            ("reaction_leaderboard_profiles", "telegram_id", telegram_id),
            ("reaction_leaderboard_scores", "telegram_id", telegram_id),
            ("reflex_grid_scores", "telegram_id", telegram_id),
            ("site_visits", "user_id", user_id),
            ("telegram_deliveries", "telegram_id", telegram_id),
            ("delivery_progress", "recipient", telegram_id),
            ("bot_reply_buttons", "chat_id", str(telegram_id)),
        ):
            async with database.conn.execute(
                f'SELECT COUNT(*) AS count FROM "{table}" WHERE "{column}" = ?',
                (value,),
            ) as cursor:
                row = await cursor.fetchone()
            assert int(row["count"]) == 0

    await database.close()


@pytest.mark.asyncio
async def test_linked_web_session_can_use_personalized_api(temp_db_path, monkeypatch):
    database = Database(temp_db_path)
    await database.connect()
    await database.init_tables()
    mailer = MockMailer()
    auth = AuthService(database, mailer, pepper="test-pepper-with-enough-entropy")
    monkeypatch.setattr(auth_api, "get_auth_service", lambda: auth)

    await auth.register("linked@example.com", "FormulaOne-2026-Secure")
    code = str(mailer.messages[-1]["code"])
    session = await auth.verify_email("linked@example.com", code)
    request = Request({
        "type": "http",
        "method": "GET",
        "path": "/api/favorites",
        "headers": [],
        "query_string": b"",
    })

    with pytest.raises(HTTPException) as exc_info:
        await auth_api.require_hybrid_telegram_id(request, cookie_token=session.token)
    assert exc_info.value.status_code == 403

    canonical_user_id = await auth_api.require_hybrid_user_id(
        request,
        cookie_token=session.token,
    )
    assert canonical_user_id == session.user["id"]

    await database.conn.execute(
        "UPDATE users SET telegram_id = ? WHERE id = ?",
        (987654321, session.user["id"]),
    )
    await database.conn.commit()

    telegram_id = await auth_api.require_hybrid_telegram_id(
        request,
        cookie_token=session.token,
    )
    assert telegram_id == 987654321

    await database.close()


@pytest.mark.asyncio
async def test_email_only_session_can_save_and_load_predictions(temp_db_path, monkeypatch):
    """Email-only account owns predictions by users.id without a Telegram link."""
    from unittest.mock import AsyncMock

    from app.api import miniapp_api
    from app.services import prediction_service

    database = Database(temp_db_path)
    await database.connect()
    await database.init_tables()
    mailer = MockMailer()
    auth = AuthService(database, mailer, pepper="test-pepper-with-enough-entropy")
    monkeypatch.setattr(auth_api, "get_auth_service", lambda: auth)
    monkeypatch.setattr(prediction_service, "db", database)
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")

    context = {
        "status": "ok",
        "season": 2031,
        "round": 2,
        "event_name": "Email Account Grand Prix",
        "deadline_utc": "2031-03-01T12:00:00+00:00",
        "has_sprint": False,
        "is_open": True,
    }
    drivers = [
        {"code": code, "name": code}
        for code in ("VER", "NOR", "PIA", "LEC", "HAM", "RUS", "ALO", "SAI")
    ]
    monkeypatch.setattr(
        miniapp_api,
        "get_prediction_context",
        AsyncMock(return_value=context),
    )
    monkeypatch.setattr(
        miniapp_api,
        "get_prediction_drivers",
        AsyncMock(return_value=drivers),
    )

    transport = httpx.ASGITransport(app=web_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post(
            "/api/auth/register",
            json={"email": "forecast@example.com", "password": "FormulaOne-2031-Secure", "display_name": "TurboPilot"},
        )).status_code == 202
        code = str(mailer.messages[-1]["code"])
        verified = await client.post(
            "/api/auth/verify-email",
            json={"email": "forecast@example.com", "code": code},
        )
        assert verified.status_code == 200
        auth_payload = verified.json()
        assert auth_payload["user"]["telegram_id"] is None
        csrf = auth_payload["csrf_token"]
        user_id = int(auth_payload["user"]["id"])

        current = await client.get("/api/predictions/current")
        assert current.status_code == 200
        assert current.json()["profile"] == {"display_name": "TurboPilot", "completed": True}

        profile = await client.post(
            "/api/predictions/profile",
            headers={"X-CSRF-Token": csrf},
            json={"display_name": "Email Racer"},
        )
        assert profile.status_code == 200

        prediction_payload = {
            "sprint_pole_driver": None,
            "sprint_winner_driver": None,
            "pole_driver": "VER",
            "winner_driver": "VER",
            "second_driver": "NOR",
            "third_driver": "PIA",
            "fourth_driver": "LEC",
            "fifth_driver": "HAM",
            "fastest_lap_driver": "NOR",
            "first_retirement_driver": "SAI",
            "safety_car": True,
        }
        saved = await client.post(
            "/api/predictions/current",
            headers={"X-CSRF-Token": csrf},
            json=prediction_payload,
        )
        assert saved.status_code == 200
        loaded = await client.get("/api/predictions/current")
        assert loaded.status_code == 200
        assert loaded.json()["prediction"]["winner_driver"] == "VER"

        leaderboard = await client.get("/api/predictions/leaderboard")
        assert leaderboard.status_code == 200
        assert leaderboard.json()["entries"][0]["user_id"] == user_id
        assert "telegram_id" not in leaderboard.json()["entries"][0]

    async with database.conn.execute(
        "SELECT user_id FROM race_predictions WHERE season = 2031 AND round = 2"
    ) as cursor:
        row = await cursor.fetchone()
    assert row["user_id"] == user_id
    await database.close()


@pytest.mark.asyncio
async def test_forgot_password_email_link_resets_password_via_http(temp_db_path, monkeypatch):
    database = Database(temp_db_path)
    await database.connect()
    await database.init_tables()
    mailer = MockMailer()
    auth = AuthService(database, mailer, pepper="test-pepper-with-enough-entropy")
    monkeypatch.setattr(auth_api, "get_auth_service", lambda: auth)
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")
    monkeypatch.setenv("PUBLIC_WEB_URL", "https://turbotears.example")

    transport = httpx.ASGITransport(app=web_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        old_password = "FormulaOne-2026-Secure"
        new_password = "FormulaOne-2027-Recovered"
        assert (await client.post(
            "/api/auth/register",
            json={"email": "recover-api@example.com", "password": old_password, "display_name": "TurboPilot"},
        )).status_code == 202
        code = str(mailer.messages[-1]["code"])
        assert (await client.post(
            "/api/auth/verify-email",
            json={"email": "recover-api@example.com", "code": code},
        )).status_code == 200

        assert (await client.post(
            "/api/auth/password/forgot", json={"email": "recover-api@example.com"}
        )).status_code == 202
        reset_url = str(mailer.messages[-1]["reset_url"])
        assert reset_url.startswith("https://turbotears.example/reset-password?token=")
        token = parse_qs(urlparse(reset_url).query)["token"][0]

        reset = await client.post(
            "/api/auth/password/reset",
            json={
                "token": token,
                "new_password": new_password,
                "password_confirmation": new_password,
            },
        )
        assert reset.status_code == 200
        assert (await client.get("/api/auth/me")).status_code == 401
        assert (await client.post(
            "/api/auth/login",
            json={"email": "recover-api@example.com", "password": old_password},
        )).status_code == 401
        assert (await client.post(
            "/api/auth/login",
            json={"email": "recover-api@example.com", "password": new_password},
        )).status_code == 200
        assert (await client.post(
            "/api/auth/password/reset",
            json={
                "token": token,
                "new_password": "FormulaOne-2028-Another",
                "password_confirmation": "FormulaOne-2028-Another",
            },
        )).status_code == 400

    await database.close()
