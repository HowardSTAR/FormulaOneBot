"""The annual post waits for the calendar, uses public rankings and sends once."""
import base64
import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest
from PIL import Image
from aiogram import Bot

from app.services import season_review as review, telegram_outbox as outbox
from app.utils.voting_window import voting_closes_at


@pytest.mark.asyncio
@pytest.mark.parametrize("rich", [True, False])
async def test_season_review_waits_for_final_vote_and_queues_one_article(db_session, monkeypatch, rich):
    first = {"round": 1, "event_name": "Bahrain Grand Prix", "location": "Sakhir",
             "date": "2026-03-08", "race_start_utc": "2026-03-08T15:00:00Z"}
    finale = {"round": 2, "event_name": "Abu Dhabi Grand Prix", "location": "Yas Marina",
              "date": "2026-12-06", "race_start_utc": "2026-12-06T13:00:00Z"}
    closes = voting_closes_at(finale)
    release = datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setenv("TELEGRAM_SEASON_REVIEW_CHAT_ID", "-100937111")
    monkeypatch.setenv("TELEGRAM_RICH_MESSAGES", "1" if rich else "0")
    monkeypatch.setenv("BOOSTY_BLOG", "turbotears")
    monkeypatch.setattr(review, "get_season_schedule_short_async", AsyncMock(return_value=[first, finale]))
    result = AsyncMock(return_value=pd.DataFrame())
    monkeypatch.setattr(review, "get_race_results_async", result)
    standings = pd.DataFrame([{"driverCode": "ANT", "givenName": "Andrea Kimi", "familyName": "Antonelli"}])
    monkeypatch.setattr(review, "get_driver_standings_async", AsyncMock(return_value=standings))

    assert not await review.check_and_queue_season_review(now=closes-timedelta(seconds=1))
    result.assert_not_awaited()
    assert not await review.check_and_queue_season_review(now=closes)
    result.assert_not_awaited()
    assert not await review.check_and_queue_season_review(now=release)
    result.return_value = pd.DataFrame([dict(Position=i, Abbreviation=code, Points=30-i, DataComplete=True)
                                       for i, code in enumerate(["ANT", "VER", "NOR", "HAM", "ALO"], 1)])
    async with db_session.transaction() as conn:
        await conn.executemany("""INSERT INTO users (id,telegram_id,timezone,notification_channel,notification_topics)
                                  VALUES (?,?,?,?,?)""", [
            (1, 111, "Asia/Kathmandu", None, 31), (2, 222, "Europe/Moscow", "telegram", 2),
            (3, 333, "America/New_York", None, 8), (4, 444, "UTC", "inbox", 31),
            (5, 555, "UTC", "web", 31), (6, 666, "UTC", "telegram", 0), (7, 777, "UTC", None, 31),
        ])
        await conn.execute("UPDATE users SET archived_at=CURRENT_TIMESTAMP WHERE id=7")
        await conn.executemany("INSERT INTO race_votes (user_id,season,round,rating,created_at) VALUES (?,2026,?,?,?)",
                               [(1, 1, 4, "2026-03-08"), (1, 2, 5, "2026-12-07"),
                                (2, 2, 5, "2026-12-06"), (3, 2, 1, "2026-12-10")])
        await conn.executemany("INSERT INTO driver_votes (user_id,season,round,driver_code,created_at) VALUES (?,2026,?,?,?)",
                               [(1, 1, "ANT", "2026-03-08"), (1, 2, "ant", "2026-12-07"),
                                (2, 2, "VER", "2026-12-06")])
        await conn.executemany(
            "INSERT INTO reaction_leaderboard_profiles (telegram_id,display_name,leaderboard_opt_in) VALUES (?,?,?)",
            [(111, "Racer <1>", 1), (222, "Other player", 1), (333, "Private player", 0)],
        )
        for uid, milliseconds, created in [(111, 180, "2026-05-01"), (111, 210, "2026-03-04"),
                                           (222, 250, "2026-06-01"), (222, 100, "2025-12-01"),
                                           (333, 120, "2026-05-15")]:
            await conn.execute("INSERT INTO reaction_leaderboard_scores (telegram_id,time_ms,created_at) VALUES (?,?,?)",
                               (uid, milliseconds, created))
        await conn.execute("INSERT INTO race_game_scores (telegram_id,time_ms,track_id,created_at) VALUES (111,61234,'emerald-loop-v2','2026-05-01')")
        await conn.execute("INSERT INTO reflex_grid_scores (telegram_id,time_ms,mode,difficulty,score,created_at) VALUES (222,13000,'timed','easy',24,'2026-10-01')")

        await conn.executemany("INSERT INTO prediction_profiles(user_id,display_name) VALUES (?,?)",
                               [(1, "Alice <P1>"), (2, "Bob"), (3, "No forecasts")])
        await conn.executemany("""INSERT INTO race_predictions(user_id,season,round,pole_driver,
            winner_driver,second_driver,third_driver,fourth_driver,fifth_driver,fastest_lap_driver,
            first_retirement_driver,safety_car,points) VALUES (?,?,?,'VER','VER','NOR','PIA','LEC','HAM','VER','SAI',1,?)""",
            [(1, 2026, 1, 20), (1, 2026, 2, None), (2, 2026, 1, 25), (2, 2025, 1, 30)])

    assert not await review.check_and_queue_season_review(now=release)
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE race_predictions SET points=10 WHERE round=2")
        await conn.executemany("INSERT INTO reaction_leaderboard_scores(telegram_id,time_ms,created_at) VALUES (111,?,?)",
                               [(170, (release + timedelta(minutes=1)).isoformat()),
                                (100, (release + timedelta(minutes=10)).isoformat())])
    assert await review.check_and_queue_season_review(now=release+timedelta(minutes=5))
    assert not await review.check_and_queue_season_review(now=release+timedelta(minutes=15))
    key = 'season-summary:2026'
    async with outbox.connection() as conn:
        scheduled = await (await conn.execute(
            "SELECT telegram_id,next_attempt FROM telegram_deliveries WHERE event_key=?", (key,))).fetchall()
        assert {uid: datetime.fromtimestamp(due, timezone.utc).strftime("%H:%M") for uid, due in scheduled} == {
            111: "06:15", 222: "09:00", 333: "17:00",
        }
        stored = await (await conn.execute("SELECT payload FROM delivery_payloads WHERE event_key=?", (key,))).fetchone()
    action = json.loads(stored["payload"])["actions"][0]
    assert action["method"] == "send_rich_message"
    blocks = action["kwargs"]["rich_message"]["blocks"]
    photos = [block["photo"]["media"] for block in blocks if block["type"] == "photo"]
    assert [photo["filename"] for photo in photos] == [
        f"2026-{name}.png" for name in ("predictions", "reaction", "reflex-timed", "emerald", "stages", "drivers")
    ]
    assert blocks[0]["text"] == "Итоги сезона 2026"
    assert not any(b["type"] == "details" for b in blocks)
    assert "Спасибо, что поддерживали" in blocks[-1]["text"]
    assert any("Alice <P1> · 30 очков" in b.get("text", "") for b in blocks)
    assert Image.open(io.BytesIO(base64.b64decode(photos[0]["_file"]))).width == 1080
    paragraphs = [block["text"] for block in blocks if block["type"] == "paragraph"]
    assert "Спасибо" in paragraphs[0] and "межсезонье" in paragraphs[0]
    assert any("Abu Dhabi Grand Prix · 5.00/5" in text for text in paragraphs)
    assert any("Andrea Kimi Antonelli · 2" in text for text in paragraphs)
    assert any("Racer <1> · 170 мс" in text and "Other player · 250 мс" in text for text in paragraphs)
    assert not any("Private player" in text for text in paragraphs)
    assert any("Other player · 24" in text for text in paragraphs)
    assert any("Racer <1> · 01:01.234" in text for text in paragraphs)

    clock = release + timedelta(minutes=5)
    monkeypatch.setattr(outbox, "time", SimpleNamespace(time=lambda: clock.timestamp()))
    uploaded = SimpleNamespace(blocks=[
        SimpleNamespace(type="photo", photo=[SimpleNamespace(file_id=f"image-{i}", width=1080, height=1350)])
        for i in range(len(photos))
    ])
    bot = SimpleNamespace(send_media_group=AsyncMock(return_value=[SimpleNamespace(message_id=123)]),
                          send_rich_message=AsyncMock(return_value=SimpleNamespace(message_id=123, rich_message=uploaded)))
    await outbox.drain(bot)
    await outbox.drain(bot)
    send = bot.send_rich_message if rich else bot.send_media_group
    send.assert_awaited_once()
    assert send.await_args.kwargs["chat_id"] == 111
    if not rich:
        assert len(send.await_args.kwargs["media"]) == 6
        assert "Alice &lt;P1&gt;" in send.await_args.kwargs["media"][0].caption
        last = send.await_args.kwargs["media"][-1].caption
        assert blocks[-1]["text"] in last and 'href="https://boosty.to/turbotears">Поддержать</a>' in last
        assert "reply_markup" not in send.await_args.kwargs
    else:
        [[support]] = send.await_args.kwargs["reply_markup"].inline_keyboard
        assert support.text == "Поддержать" and support.url == "https://boosty.to/turbotears"
        card = send.await_args.kwargs["rich_message"]
        # Exercise aiogram's actual multipart encoding without opening a network connection.
        client = Bot("123456:offline-test")
        files = {}
        payload = json.loads(client.session.prepare_value(card, bot=client, files=files))
        attachments = [b["photo"]["media"] for b in payload["blocks"] if b["type"] == "photo"]
        assert len(attachments) == len(files) == 6
        assert all(files[ref.removeprefix("attach://")].data.startswith(b"\x89PNG") for ref in attachments)
        assert any("31 декабря" in text and "00:00 UTC" in text for text in paragraphs)
    assert await outbox.delivery_counts(key) == {"sent": 1, "pending": 2}
    clock = release.replace(hour=8, minute=59, second=59)
    await outbox.drain(bot)
    send.assert_awaited_once()
    clock += timedelta(seconds=1)
    await outbox.drain(bot)
    assert [call.kwargs["chat_id"] for call in send.await_args_list] == [111, 222]
    if rich:
        reused = send.await_args.kwargs["rich_message"].blocks
        assert [b.photo.media for b in reused if b.type == "photo"] == [f"image-{i}" for i in range(6)]
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE users SET notification_channel='web' WHERE id=3")
    clock = release.replace(hour=17)
    await outbox.drain(bot)
    assert await outbox.delivery_counts(key) == {"sent": 2, "cancelled": 1}
    assert not await review.check_and_queue_season_review(now=clock)
    assert send.await_count == 2


@pytest.mark.asyncio
async def test_predictions_top_ten_keeps_zero_points_and_matches_public_tiebreak(db_session, monkeypatch):
    monkeypatch.setenv("BOOSTY_BLOG", "demo-blog")
    async with db_session.transaction() as conn:
        await conn.executemany("INSERT INTO users (id,telegram_id) VALUES (?,?)", [(i, 900+i) for i in range(1, 14)])
        await conn.executemany("INSERT INTO prediction_profiles(user_id,display_name) VALUES (?,?)",
                               [(i, f"Player {i}") for i in range(1, 14)])
        await conn.execute("UPDATE users SET archived_at=CURRENT_TIMESTAMP WHERE id=13")
        await conn.executemany("""INSERT INTO race_predictions(user_id,season,round,pole_driver,
            winner_driver,second_driver,third_driver,fourth_driver,fifth_driver,fastest_lap_driver,
            first_retirement_driver,safety_car,points) VALUES (?,2026,?,'VER','VER','NOR','PIA','LEC','HAM','VER','SAI',1,?)""",
            [(i, 1, i) for i in range(1, 13)] + [(11, 2, 0), (11, 4, 1), (13, 1, 30)])
        section = await review._predictions(conn, 2026, {1, 2, 3, 4})
    assert len(section.rows) == 10
    expected = [11, 12, 10, 9, 8, 7, 6, 5, 4, 3]
    assert [r["name"] for r in section.rows] == [f"Player {i}" for i in expected]
    assert section.rows[0]["detail"] == "1–2, 4" and section.rows[0]["count"] == 3
    assert section.rows[0]["value"] == section.rows[1]["value"] == "12"
    actions = await review._post_actions(2026, [section], datetime(2026, 12, 13, tzinfo=timezone.utc))
    fallback = actions[0]["kwargs"]["_fallback_actions"][0]
    assert fallback["method"] == "send_photo"
    assert fallback["kwargs"]["reply_markup"]["inline_keyboard"][0][0]["url"] == "https://boosty.to/demo-blog"

def test_sunday_after_final_race_week_includes_extreme_zones_and_year_change():
    finale = {"round": 22, "date": "2026-12-26", "race_start_utc": "2026-12-26T14:00:00Z"}
    schedule = [finale, {"round": 23, "is_cancelled": True}, {"is_testing": True}]
    prepare = datetime(2027, 1, 2, 21, tzinfo=timezone.utc)
    assert review._closed_season(schedule, prepare - timedelta(seconds=1)) is None
    _, number, _, day, expires = review._closed_season(schedule, prepare)
    assert number == 22 and day.isoformat() == "2027-01-03"
    assert review._local_noon(day, "Pacific/Kiritimati") == (prepare + timedelta(hours=1)).timestamp()
    assert review._local_noon(day, "Etc/GMT+12") == (expires - timedelta(hours=1)).timestamp()
    assert review._local_noon(day, "bad/zone") == review._local_noon(day, "Europe/Moscow")
    assert review._closed_season(schedule, expires) is None
