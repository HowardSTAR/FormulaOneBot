from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest
from aiogram.types import InputMediaPhoto

from app.utils.safe_send import safe_send_media_group


DRIVERS = ["VER", "NOR", "PIA", "LEC", "HAM", "RUS", "ALO", "SAI"]


@pytest.mark.asyncio
async def test_prediction_leaderboard_respects_broadcast_season(api_client, monkeypatch):
    from app.api import miniapp_api

    leaderboard = AsyncMock(return_value={'season': 2025, 'entries': [], 'rounds': []})
    monkeypatch.setattr(miniapp_api, 'get_prediction_leaderboard', leaderboard)
    response = await api_client.get('/api/predictions/leaderboard?season=2025')
    assert response.status_code == 200
    assert response.json()['season'] == 2025
    leaderboard.assert_awaited_once_with(2025)
    assert (await api_client.get('/api/predictions/leaderboard?season=0')).status_code == 422


def prediction_payload() -> dict:
    return {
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


def test_broadcast_payload_preserves_telegram_formatting():
    """Подпись альбома сохраняет entities после удаления команды."""
    from app.handlers.secret import _broadcast_html_payload

    message = type("BroadcastMessage", (), {"html_text": "/broadcast <b>Важный текст</b>"})()
    assert _broadcast_html_payload(message) == "<b>Важный текст</b>"


@pytest.mark.asyncio
async def test_long_broadcast_text_is_split_at_telegram_limit():
    """Текст длиннее 4096 символов отправляется безопасными отдельными сообщениями."""
    from app.handlers.secret import _send_broadcast_text

    bot = AsyncMock()
    plain = "A" * 8500
    with patch("app.handlers.secret.safe_send_message", new_callable=AsyncMock, return_value=True) as send:
        assert await _send_broadcast_text(
            bot,
            12345,
            plain,
            plain,
            disable_notification=False,
        )
    assert send.await_count == 3
    assert all(len(call.args[2]) <= 4000 for call in send.await_args_list)


def test_prediction_fallback_excludes_unavailable_api_categories():
    """Нет данных по SC/первому сходу/лучшему кругу — категории остаются недоступными."""
    from app.services.prediction_service import build_actual_answers

    race = pd.DataFrame([
        {"Position": 1, "Abbreviation": "VER"},
        {"Position": 2, "Abbreviation": "NOR"},
        {"Position": 3, "Abbreviation": "PIA"},
        {"Position": 4, "Abbreviation": "LEC"},
        {"Position": 5, "Abbreviation": "HAM"},
    ])
    answers = build_actual_answers(race, [{"position": 1, "driver": "VER"}])
    assert answers["pole_driver"] == "VER"
    assert answers["winner_driver"] == "VER"
    assert answers["safety_car"] is None
    assert answers["first_retirement_driver"] is None
    assert answers["fastest_lap_driver"] is None


def test_prediction_open_trigger_at_fp1():
    from app.services.prediction_service import get_prediction_window

    event = {
        "first_session_start_utc": "2030-05-10T07:00:00Z",
        "practice1_start_utc": "2030-05-10T08:00:00Z",
        "practice2_start_utc": "2030-05-10T12:00:00Z",
        "quali_start_utc": "2030-05-11T10:00:00Z",
    }
    assert get_prediction_window(event)[0] == datetime(2030, 5, 10, 8, tzinfo=timezone.utc)
    del event["practice1_start_utc"]
    assert get_prediction_window(event)[0] == datetime(2030, 5, 10, 7, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_prediction_window_boundaries_are_fp1_inclusive_and_quali_exclusive():
    """The server is closed before FP1, open at FP1, and closed exactly at qualifying."""
    from app.services.prediction_service import get_prediction_context

    fp1 = datetime(2030, 5, 10, 8, 0, tzinfo=timezone.utc)
    quali = datetime(2030, 5, 11, 12, 0, tzinfo=timezone.utc)
    event = {
        "round": 4,
        "event_name": "Boundary Grand Prix",
        "practice1_start_utc": fp1.isoformat(),
        "first_session_start_utc": fp1.isoformat(),
        "quali_start_utc": quali.isoformat(),
        "race_start_utc": (quali + timedelta(days=1)).isoformat(),
    }
    with patch(
        "app.services.prediction_service.get_season_schedule_short_async",
        new_callable=AsyncMock,
        return_value=[event],
    ):
        before = await get_prediction_context(fp1 - timedelta(microseconds=1))
        opened = await get_prediction_context(fp1)
        during = await get_prediction_context(quali - timedelta(microseconds=1))
        closed = await get_prediction_context(quali)

    assert before["is_open"] is False
    assert opened["is_open"] is True
    assert during["is_open"] is True
    assert closed["is_open"] is False
    assert opened["opens_at_utc"] == fp1.isoformat()
    assert opened["deadline_utc"] == quali.isoformat()


def test_sprint_prediction_window_uses_fp1_and_grand_prix_qualifying_cutoff():
    """Sprint weekends share the FP1 opening and lock GP picks at Grand Prix qualifying."""
    from app.services.prediction_service import get_prediction_window

    opens_at, deadline = get_prediction_window({
        "practice1_start_utc": "2030-05-10T10:00:00+03:00",
        "first_session_start_utc": "2030-05-10T07:00:00Z",
        "sprint_quali_start_utc": "2030-05-10T15:30:00+03:00",
        "sprint_start_utc": "2030-05-11T12:00:00Z",
        "quali_start_utc": "2030-05-11T16:00:00Z",
    })
    assert opens_at == datetime(2030, 5, 10, 7, 0, tzinfo=timezone.utc)
    assert deadline == datetime(2030, 5, 11, 16, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_prediction_open_notification_publishes_to_inbox_and_telegram_at_fp1(api_client, monkeypatch):
    from app.db import db
    await db.conn.execute('INSERT INTO users(telegram_id) VALUES(12345)')
    await db.conn.commit()
    publish = AsyncMock()
    monkeypatch.setattr('app.services.prediction_notifications.publish_web', publish)
    monkeypatch.setenv('MINI_APP_URL', 'https://example.test')
    from app.services.prediction_notifications import check_and_notify_predictions

    now = datetime.now(timezone.utc)
    event = {
        "round": 8,
        "event_name": "Invitation Grand Prix",
        "practice1_start_utc": (now - timedelta(seconds=1)).isoformat(),
        "first_session_start_utc": (now - timedelta(seconds=1)).isoformat(),
        "quali_start_utc": (now + timedelta(hours=3)).isoformat(),
        "race_start_utc": (now + timedelta(days=2)).isoformat(),
    }
    bot = AsyncMock()
    with patch(
        "app.services.prediction_notifications.get_season_schedule_short_async",
        new_callable=AsyncMock,
        return_value=[event],
    ), patch(
        "app.services.prediction_notifications.get_notification_state",
        new_callable=AsyncMock,
        return_value={"opened_sent": False, "results_sent": False},
    ), patch(
        "app.services.prediction_notifications.get_users_with_settings",
        new_callable=AsyncMock,
        return_value=[(12345, "UTC", 60, 1)],
    ), patch(
        "app.services.prediction_notifications.mark_notification_state",
        new_callable=AsyncMock,
    ) as mark_state:
        await check_and_notify_predictions(bot)

    bot.send_message.assert_awaited_once()
    sent = bot.send_message.await_args.kwargs
    assert sent["chat_id"] == 12345 and "Открыт приём прогнозов" in sent["text"]
    assert sent["reply_markup"].inline_keyboard[0][0].web_app.url.endswith('/predictions?tab=form')
    publish.assert_awaited_once()
    assert publish.await_args.args[0] == f"prediction-open:{now.year}:8"
    assert "Открыт приём прогнозов" in publish.await_args.args[2]
    assert publish.await_args.args[3] == "/predictions?tab=form"
    mark_state.assert_awaited_once_with(now.year, 8, "opened_sent")


@pytest.mark.asyncio
async def test_unconfirmed_prediction_facts_are_labelled_preliminary():
    from app.services import prediction_notifications as notifications
    with patch.object(notifications, "mini_app_button", new_callable=AsyncMock, return_value=None), \
         patch.object(notifications, "publish_web", new_callable=AsyncMock) as web, \
         patch.object(notifications, "_queue_prediction", new_callable=AsyncMock) as queue:
        await notifications._send_prediction_results(
            object(), {"event_name": "Test GP", "season": 2026, "round": 15},
            [{"display_name": "Fan", "points": 12, "max_points": 31}], [(123, "UTC")],
            provisional=True,
        )
    assert "Предварительные итоги" in queue.await_args.args[3]
    assert "могут измениться" in queue.await_args.args[3]
    assert "Предварительные итоги" in web.await_args.args[1]


@pytest.mark.asyncio
async def test_prediction_profile_scoring_and_leaderboard(api_client):
    """Профиль, прогноз, расчёт этапа и общая таблица используют одну историю БД."""
    from app.services.prediction_service import (
        get_prediction_leaderboard,
        save_prediction_profile,
        save_user_prediction,
        score_prediction_round,
    )

    from app.db import get_or_create_user

    user_id = await get_or_create_user(999888)
    await save_prediction_profile(user_id, "Test Racer")
    await save_user_prediction(
        user_id,
        2030,
        4,
        prediction_payload(),
        allowed_driver_codes=set(DRIVERS),
    )
    answers = prediction_payload() | {
        "fastest_lap_driver": None,
        "first_retirement_driver": None,
        "safety_car": None,
    }
    score = await score_prediction_round(2030, 4, "Test Grand Prix", answers)
    assert score["max_points"] == 31
    assert score["scored"] == 1
    leaderboard = await get_prediction_leaderboard()
    entry = next(item for item in leaderboard["entries"] if item["display_name"] == "Test Racer")
    assert entry["total_points"] == 31
    assert entry["best_points"] == 31
    assert entry["average_points"] == 31.0
    assert entry["wins"] == 1
    assert entry["history"][0]["max_points"] == 31
    assert leaderboard["rounds"][0]["short_code"] == "TES"


def test_prediction_points_follow_2026_matrix():
    """Матрица учитывает точные спринты и отклонение финишной позиции до трёх мест."""
    from app.services.prediction_service import calculate_prediction_points

    prediction = prediction_payload() | {
        "sprint_pole_driver": "VER",
        "sprint_winner_driver": "NOR",
        "winner_driver": "NOR",
        "second_driver": "VER",
    }
    answers = {
        **prediction_payload(),
        "sprint_pole_driver": "VER",
        "sprint_winner_driver": "NOR",
        "_race_positions": {
            "VER": 1,
            "NOR": 2,
            "PIA": 3,
            "LEC": 4,
            "HAM": 5,
        },
    }
    assert calculate_prediction_points(prediction, answers) == 36


@pytest.mark.asyncio
async def test_prediction_schema_contains_optional_sprint_columns(api_client):
    """Миграция создаёт nullable спринт-поля и в прогнозах, и в итогах этапа."""
    from app.db import db

    async with db.conn.execute("SELECT column_name AS name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='prediction_profiles'") as cursor:
        profile_columns = {row["name"]: row for row in await cursor.fetchall()}
    assert "user_id" in profile_columns
    assert "telegram_id" not in profile_columns

    for table_name in ("race_predictions", "prediction_round_results"):
        async with db.conn.execute("SELECT column_name AS name, is_nullable FROM information_schema.columns "
                                   "WHERE table_schema=current_schema() AND table_name=?", (table_name,)) as cursor:
            columns = {row["name"]: row for row in await cursor.fetchall()}
        assert "sprint_pole_driver" in columns
        assert "sprint_winner_driver" in columns
        assert columns["sprint_pole_driver"]["is_nullable"] == "YES"


@pytest.mark.asyncio
async def test_profile_is_keyed_by_internal_id(db_session):
    from app.db import get_or_create_user
    from app.services.prediction_service import save_prediction_profile
    uid = await get_or_create_user(9999999999)
    await save_prediction_profile(uid, "QA Racer")
    await db_session.init_tables()
    row = await (await db_session.conn.execute("SELECT user_id,display_name FROM prediction_profiles")).fetchone()
    assert tuple(row) == (uid, "QA Racer")


@pytest.mark.asyncio
async def test_prediction_api_rejects_after_deadline(api_client):
    """Сервер отклоняет запись после квалификации независимо от клиентской блокировки."""
    with patch("app.api.miniapp_api.get_prediction_context", new_callable=AsyncMock) as context:
        context.return_value = {
            "status": "ok",
            "season": 2030,
            "round": 3,
            "event_name": "Closed GP",
            "is_open": False,
        }
        response = await api_client.post("/api/predictions/current", json=prediction_payload())
    assert response.status_code == 409
    assert "квалификация" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_safe_send_media_group_preserves_album_caption():
    """Telegram-альбом отправляется одним sendMediaGroup, caption находится на первом фото."""
    bot = AsyncMock()
    media = [
        InputMediaPhoto(media="file-1", caption="<b>Рассылка</b>", parse_mode="HTML"),
        InputMediaPhoto(media="file-2"),
    ]
    assert await safe_send_media_group(bot, 12345, media, disable_notification=True)
    bot.send_media_group.assert_awaited_once()
    sent_media = bot.send_media_group.await_args.kwargs["media"]
    assert sent_media[0].caption == "<b>Рассылка</b>"
    assert sent_media[1].caption is None


@pytest.mark.asyncio
async def test_bahrain_gp_picks_remain_open_without_rewriting_sprint(api_client, monkeypatch):
    from app.db import get_or_create_user
    from app.services import prediction_service as service

    class Clock(datetime):
        instant = datetime(2027, 3, 12, 14, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.instant

    monkeypatch.setattr(service, "datetime", Clock)
    user = await get_or_create_user(999889)
    await service.save_prediction_profile(user, "Sprint racer")
    context = await service.get_prediction_context()
    assert context["has_sprint"] and context["is_open"]
    assert context["deadline_utc"] == "2027-03-13T16:00:00+00:00"
    args = dict(require_sprint=True, deadline_utc=context["deadline_utc"],
                sprint_deadline_utc=context["sprint_deadline_utc"])
    payload = prediction_payload() | {"sprint_pole_driver": "NOR", "sprint_winner_driver": "VER"}
    sprint = service.parse_utc(context["sprint_deadline_utc"])
    cutoff = service.parse_utc(context["deadline_utc"])
    Clock.instant = sprint - timedelta(seconds=1)
    await service.save_user_prediction(user, 2027, 1, payload, **args)
    Clock.instant = sprint
    assert (await service.get_prediction_context())["is_open"]
    payload.update(sprint_winner_driver="PIA", pole_driver="LEC")
    saved = await service.save_user_prediction(user, 2027, 1, payload, **args)
    assert saved["sprint_winner_driver"] == "VER" and saved["pole_driver"] == "LEC"
    late = await get_or_create_user(999890)
    await service.save_prediction_profile(late, "Late racer")
    assert (await service.save_user_prediction(late, 2027, 1, payload, **args))["sprint_pole_driver"] is None
    for instant, pole in ((sprint + timedelta(seconds=1), "NOR"), (cutoff - timedelta(seconds=1), "HAM")):
        Clock.instant = instant
        saved = await service.save_user_prediction(user, 2027, 1, payload | {"pole_driver": pole}, **args)
        assert saved["sprint_winner_driver"] == "VER" and saved["pole_driver"] == pole
    for instant in (cutoff, cutoff + timedelta(seconds=1)):
        Clock.instant = instant
        assert not (await service.get_prediction_context())["is_open"]
        with pytest.raises(service.PredictionWindowClosed):
            await service.save_user_prediction(user, 2027, 1, payload, **args)
        assert (await service.get_user_prediction(user, 2027, 1))["pole_driver"] == "HAM"


@pytest.mark.asyncio
async def test_forecast_does_not_move_to_another_round_in_an_old_tab(api_client, monkeypatch):
    from app.api import miniapp_api as api
    from app.db import get_or_create_user
    from app.services import prediction_service as service

    user = await get_or_create_user(999888)
    await service.save_prediction_profile(user, "Old tab")
    context = {"season": 2027, "round": 2, "status": "ok", "is_open": True}
    monkeypatch.setattr(api, "get_prediction_context", AsyncMock(return_value=context))
    monkeypatch.setattr(api, "get_prediction_drivers", AsyncMock(return_value=[{"code": c} for c in DRIVERS]))
    for season, number in ((2026, 2), (2027, 1)):
        payload = prediction_payload() | {"season": season, "round": number}
        assert (await api_client.post("/api/predictions/current", json=payload)).status_code == 409
        assert not await service.get_user_prediction(user, 2027, 2)
    payload = prediction_payload() | {"season": 2027, "round": 2}
    assert (await api_client.post("/api/predictions/current", json=payload)).status_code == 200
