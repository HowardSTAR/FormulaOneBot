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

from app.services import season_review as review, telegram_outbox as outbox
from app.utils.voting_window import voting_closes_at


@pytest.mark.asyncio
@pytest.mark.parametrize("rich", [True, False])
async def test_season_review_waits_for_final_vote_and_queues_one_five_card_post(db_session, monkeypatch, rich):
    first = {"round": 1, "event_name": "Bahrain Grand Prix", "location": "Sakhir",
             "date": "2026-03-08", "race_start_utc": "2026-03-08T15:00:00Z"}
    finale = {"round": 2, "event_name": "Abu Dhabi Grand Prix", "location": "Yas Marina",
              "date": "2026-12-06", "race_start_utc": "2026-12-06T13:00:00Z"}
    closes = voting_closes_at(finale)
    monkeypatch.setenv("TELEGRAM_SEASON_REVIEW_CHAT_ID", "-100937111")
    monkeypatch.setenv("TELEGRAM_RICH_MESSAGES", "1" if rich else "0")
    monkeypatch.setattr(review, "get_season_schedule_short_async", AsyncMock(return_value=[first, finale]))
    result = AsyncMock(return_value=pd.DataFrame())
    monkeypatch.setattr(review, "get_race_results_async", result)
    standings = pd.DataFrame([{"driverCode": "ANT", "givenName": "Andrea Kimi", "familyName": "Antonelli"}])
    monkeypatch.setattr(review, "get_driver_standings_async", AsyncMock(return_value=standings))

    assert not await review.check_and_queue_season_review(now=closes-timedelta(seconds=1))
    result.assert_not_awaited()
    assert not await review.check_and_queue_season_review(now=closes)
    result.return_value = pd.DataFrame([dict(Position=i, Abbreviation=code, Points=30-i, DataComplete=True)
                                       for i, code in enumerate(["ANT", "VER", "NOR", "HAM", "ALO"], 1)])
    async with db_session.transaction() as conn:
        await conn.executemany("INSERT INTO users (id,telegram_id) VALUES (?,?)", [(1, 111), (2, 222), (3, 333)])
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

    assert await review.check_and_queue_season_review(now=closes)
    assert not await review.check_and_queue_season_review(now=closes+timedelta(minutes=15))
    key = 'season-review:2026'
    async with outbox.connection() as conn:
        stored = await (await conn.execute("SELECT payload FROM delivery_payloads WHERE event_key=?", (key,))).fetchone()
    action = json.loads(stored["payload"])["actions"][0]
    assert action["method"] == "send_rich_message"
    blocks = action["kwargs"]["rich_message"]["blocks"]
    photos = [block["photo"]["media"] for block in blocks if block["type"] == "photo"]
    assert len(photos) == 5
    assert Image.open(io.BytesIO(base64.b64decode(photos[0]["_file"]))).width == 1080
    paragraphs = [block["text"] for block in blocks if block["type"] == "paragraph"]
    assert "Спасибо" in paragraphs[0] and "межсезонье" in paragraphs[0]
    assert any("Abu Dhabi Grand Prix · 5.00/5" in text for text in paragraphs)
    assert any("Andrea Kimi Antonelli · 2" in text for text in paragraphs)
    assert any("Racer <1> · 180 мс" in text and "Other player · 250 мс" in text for text in paragraphs)
    assert not any("Private player" in text for text in paragraphs)
    assert any("Other player · 24" in text for text in paragraphs)
    assert any("Racer <1> · 01:01.234" in text for text in paragraphs)

    monkeypatch.setattr(outbox, "time", SimpleNamespace(time=lambda: (closes+timedelta(minutes=15)).timestamp()))
    bot = SimpleNamespace(send_media_group=AsyncMock(return_value=[SimpleNamespace(message_id=123)]),
                          send_rich_message=AsyncMock(return_value=SimpleNamespace(message_id=123)))
    await outbox.drain(bot)
    await outbox.drain(bot)
    send = bot.send_rich_message if rich else bot.send_media_group
    send.assert_awaited_once()
    assert send.await_args.kwargs["chat_id"] == -100937111
    if not rich:
        assert len(send.await_args.kwargs["media"]) == 5
    assert await outbox.delivery_counts(key) == {"sent": 1}
