"""
Тесты уведомлений (user/group formatting).
"""
import io
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest
from aiogram.types import BufferedInputFile

from app.utils.notifications import (
    GROUP_TIMEZONE,
    _voting_closes_at,
    check_and_send_notifications,
    check_and_send_results,
    check_and_send_session_results,
    check_and_notify_quali,
    check_and_notify_voting_results,
    get_notification_text,
    initialize_result_notification_state,
)
from app.utils.safe_send import safe_send_photo


@pytest.fixture(autouse=True)
def isolated_delivery_receipts(monkeypatch):
    # This module covers the retained image transport. Native cards have their
    # own isolated tests; no new adapter may touch a real DB from legacy mocks.
    monkeypatch.setenv("TELEGRAM_RICH_MESSAGES", "0")
    monkeypatch.setattr("app.utils.notifications.get_race_recap", AsyncMock(return_value={"items": []}))
    monkeypatch.setattr("app.utils.notifications.get_constructor_standings_async", AsyncMock(return_value=pd.DataFrame()))
    monkeypatch.setattr("app.utils.notifications.get_last_notified_recap_round", AsyncMock(return_value=None))
    monkeypatch.setattr("app.utils.notifications.set_last_notified_recap_round", AsyncMock())
    with patch("app.utils.notifications.was_reminder_sent", AsyncMock(return_value=False)), patch(
        "app.utils.notifications.set_reminder_sent", AsyncMock()
    ), patch(
        "app.utils.notifications.get_all_group_chats", AsyncMock(return_value=[])
    ):
        yield


def _emit_preview(request: pytest.FixtureRequest, label: str, text: str) -> None:
    """Always show rendered message preview in pytest output."""
    tr = request.config.pluginmanager.getplugin("terminalreporter")
    if tr is None:
        return
    tr.write_line(f"[PREVIEW] {label}")
    for line in text.splitlines():
        tr.write_line(f"          {line}")


def test_group_notifications_no_time_line(request: pytest.FixtureRequest):
    """В групповых чатах не показываем строку «Начало в HH:MM (UTC)», только заголовок, через, трасса, дата."""
    race = {
        "event_name": "Bahrain Grand Prix",
        "location": "Sakhir",
        "race_start_utc": "2026-03-01T15:00:00+00:00",
    }

    text = get_notification_text(race, GROUP_TIMEZONE, minutes_left=60, for_quali=False, for_group=True)
    _emit_preview(request, "Group race reminder", text)

    assert GROUP_TIMEZONE == "UTC"
    assert "Скоро гонка" in text
    assert "Через" in text and "старт:" in text
    assert "Трасса:" in text and "Sakhir" in text
    assert "Дата:" in text and "01.03.2026" in text
    assert "Начало в" not in text
    assert "UTC" not in text


def test_private_notifications_keep_user_timezone_wording(request: pytest.FixtureRequest):
    race = {
        "event_name": "Bahrain Grand Prix",
        "location": "Sakhir",
        "race_start_utc": "2026-03-01T15:00:00+00:00",
    }

    text = get_notification_text(race, "Europe/Moscow", minutes_left=60, for_quali=False)
    _emit_preview(request, "Private race reminder", text)

    assert "18:00" in text
    assert "по вашему времени" in text


def test_notification_text_contains_local_date(request: pytest.FixtureRequest):
    race = {
        "event_name": "Bahrain Grand Prix",
        "location": "Sakhir",
        "race_start_utc": "2026-03-01T23:30:00+00:00",
    }

    text = get_notification_text(race, "Europe/Moscow", minutes_left=60, for_quali=False)
    _emit_preview(request, "Private race reminder with local date", text)

    assert "📅" in text
    assert "02.03.2026" in text


@pytest.mark.parametrize("minutes,ru,en", [
    (15, "Через 15 мин.", "In 15 min"), (30, "Через 30 мин.", "In 30 min"),
    (60, "Через 1 ч.", "In 1 h"), (120, "Через 2 ч.", "In 2 h"),
    (1440, "Через 24 ч.", "In 24 h"),
])
async def test_preseason_reminders_use_actual_start(monkeypatch, minutes, ru, en):
    from app.utils import notifications as n

    start = datetime.now(timezone.utc) + timedelta(minutes=minutes, seconds=-2)
    event = dict(is_testing=True, event_name="Day 1 & 2", location="Sakhir <B>",
                 race_start_utc=start.isoformat())
    users = [(111, "UTC", minutes, 1, 4, False, None, "ru"),
             (222, "UTC", minutes, 1, 4, False, None, "en")]
    monkeypatch.setattr(n, "get_season_schedule_short_async", AsyncMock(return_value=[event]))
    monkeypatch.setattr(n, "get_users_with_settings", AsyncMock(return_value=users))
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(n, "safe_send_message", send)
    await check_and_send_notifications(None)
    assert send.await_count == 2
    for call, title, countdown in zip(send.await_args_list, ("Предсезонные тесты", "Pre-season testing"), (ru, en)):
        text = call.args[2]
        assert title in text and countdown in text
        assert "завтра" not in text and "Tomorrow" not in text
        assert "Day 1 &amp; 2" in text and "Sakhir &lt;B&gt;" in text
        assert f'unix="{int(start.timestamp())}" format="r"' in text
        assert start.strftime("%H:%M") in text
        assert call.kwargs["expires"] == start.timestamp()
    group = get_notification_text(event, "UTC", minutes, for_group=True)
    assert "Предсезонные тесты" in group and ru in group and "Начало в" not in group


def test_voting_results_deadline_matches_moscow_wednesday():
    """Sunday's voting closes on Wednesday at midnight Moscow time."""
    closes_at = _voting_closes_at({
        "date": "2026-07-19",
        "race_start_utc": "2026-07-19T13:00:00+00:00",
    })
    assert closes_at == datetime(2026, 7, 21, 21, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_prediction_window", [True, False])
async def test_two_hour_qualifying_reminder_survives_prediction_closing(has_prediction_window):
    now = datetime.now(timezone.utc)
    event = {
        "round": 8, "event_name": "Test Grand Prix", "location": "Test",
        "quali_start_utc": (now + timedelta(minutes=120)).isoformat(),
    }
    if has_prediction_window:
        event["practice1_start_utc"] = (now - timedelta(days=1)).isoformat()
    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock, return_value=[event]), \
         patch("app.utils.notifications.get_users_with_settings", new_callable=AsyncMock, return_value=[(111, "UTC", 120, 1, 31)]), \
         patch("app.utils.notifications.was_reminder_sent", new_callable=AsyncMock, return_value=False), \
         patch("app.utils.notifications.set_reminder_sent", new_callable=AsyncMock), \
         patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock, return_value=[]), \
         patch("app.utils.notifications.safe_send_message", new_callable=AsyncMock) as send:
        await check_and_send_notifications(bot=object())
    assert send.await_count == 1


@pytest.mark.asyncio
async def test_voting_results_do_not_depend_on_external_race_results():
    """Итоги из локальных голосов доставляются даже без внешнего протокола гонки."""
    schedule = [{"round": 1, "event_name": "Australian GP", "date": "2026-01-01"}]

    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_last_notified_voting_round", new_callable=AsyncMock) as m_last, \
            patch("app.utils.notifications.get_users_with_settings", new_callable=AsyncMock) as m_users, \
            patch("app.utils.notifications.get_race_avg_for_round", new_callable=AsyncMock) as m_avg, \
            patch("app.utils.notifications.get_driver_vote_winner", new_callable=AsyncMock) as m_winner, \
            patch("app.utils.notifications.get_driver_full_name_async", new_callable=AsyncMock) as m_name, \
            patch("app.utils.notifications.was_reminder_sent", new_callable=AsyncMock) as m_was_sent, \
            patch("app.utils.notifications.set_reminder_sent", new_callable=AsyncMock) as m_set_sent, \
            patch("app.utils.notifications.safe_send_message", new_callable=AsyncMock) as m_send:
        m_sched.return_value = schedule
        m_last.return_value = None
        m_users.return_value = [(111, "Europe/Moscow", 60, 1)]
        m_avg.return_value = (4.5, 12)
        m_winner.return_value = ("PIA", 8)
        m_name.return_value = "Oscar Piastri"
        m_was_sent.return_value = False
        m_send.return_value = True

        await check_and_notify_voting_results(bot=object())

    m_send.assert_awaited_once()
    assert "4.5" in m_send.await_args.args[2]
    assert "Oscar Piastri" in m_send.await_args.args[2]
    m_set_sent.assert_awaited_once()


@pytest.mark.asyncio
async def test_check_and_send_notifications_sends_sprint_events(request: pytest.FixtureRequest):
    now = datetime.now(timezone.utc)
    sprint_quali_dt = (now + timedelta(minutes=60)).isoformat()
    sprint_race_dt = (now + timedelta(minutes=61)).isoformat()
    schedule = [{
        "round": 3,
        "event_name": "Miami Grand Prix",
        "location": "Miami",
        "sprint_quali_start_utc": sprint_quali_dt,
        "sprint_start_utc": sprint_race_dt,
    }]

    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_users_with_settings", new_callable=AsyncMock) as m_users, \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock) as m_groups, \
            patch("app.utils.notifications.was_reminder_sent", new_callable=AsyncMock) as m_was_sent, \
            patch("app.utils.notifications.set_reminder_sent", new_callable=AsyncMock) as m_set_sent, \
            patch("app.utils.notifications.safe_send_message", new_callable=AsyncMock) as m_send:
        m_sched.return_value = schedule
        m_users.return_value = [(111, "Europe/Moscow", 60, 1)]
        m_groups.return_value = []
        m_was_sent.return_value = False
        m_send.return_value = True

        await check_and_send_notifications(bot=object())

    sent_texts = [call.args[2] for call in m_send.await_args_list if len(call.args) >= 3]
    for idx, preview in enumerate(sent_texts, start=1):
        _emit_preview(request, f"Sent notification #{idx}", preview)
    assert any("Скоро спринт-квалификация" in t for t in sent_texts)
    assert any("Скоро спринт" in t for t in sent_texts)
    assert m_set_sent.await_count >= 2


@pytest.mark.asyncio
async def test_check_and_send_results_does_not_mark_round_when_delivery_failed():
    """Раунд не должен помечаться как отправленный, если фактическая доставка не удалась."""
    now = datetime.now(timezone.utc)
    schedule = [{
        "round": 5,
        "qualifying_status": "results_ready", "event_name": "Bahrain GP",
        "race_start_utc": (now - timedelta(hours=2)).isoformat(),
    }]
    results_df = pd.DataFrame([
        {"Position": 1, "Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 25},
    ])

    async def users_side_effect(notifications_only: bool = False):
        if notifications_only:
            return [(111, "Europe/Moscow", 60, 1)]
        return [(111, "Europe/Moscow", 60, 1)]

    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_last_notified_round", new_callable=AsyncMock) as m_last_notified, \
            patch("app.utils.notifications.get_race_results_async", new_callable=AsyncMock) as m_race_res, \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock) as m_favs, \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock) as m_groups, \
            patch("app.utils.notifications.get_users_with_settings", side_effect=users_side_effect) as m_users, \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock) as m_driver_st, \
            patch("app.utils.notifications.safe_send_photo", new_callable=AsyncMock) as m_send_photo, \
            patch("app.utils.notifications.safe_send_message", new_callable=AsyncMock) as m_send_msg, \
            patch("app.utils.notifications.RACE_RESULTS_MIN_ROWS", 1), \
            patch("app.utils.notifications.set_last_notified_round", new_callable=AsyncMock) as m_set_notified:
        m_sched.return_value = schedule
        m_last_notified.return_value = None
        m_race_res.return_value = results_df
        m_favs.return_value = {}
        m_groups.return_value = []
        m_driver_st.return_value = pd.DataFrame()
        m_send_photo.return_value = False
        m_send_msg.return_value = True

        await check_and_send_results(bot=object())

    assert m_send_photo.await_count >= 1
    assert m_set_notified.await_count == 0


@pytest.mark.asyncio
async def test_check_and_notify_quali_does_not_mark_round_when_delivery_failed():
    """Квалификационный раунд не помечается отправленным при провале доставки."""
    results = [{"position": 1, "driver": "VER", "name": "Max Verstappen", "best": "1:29.0", "gap": "1:29.0"}]

    async def users_side_effect(notifications_only: bool = False):
        if notifications_only:
            return [(111, "Europe/Moscow", 60, 1)]
        return [(111, "Europe/Moscow", 60, 1)]

    with patch("app.utils.notifications.get_quali_for_round_async", new_callable=AsyncMock) as m_latest, \
            patch("app.utils.notifications.get_last_notified_quali_round", new_callable=AsyncMock) as m_last, \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock) as m_favs, \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock) as m_groups, \
            patch("app.utils.notifications.get_users_with_settings", side_effect=users_side_effect), \
            patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock) as m_driver_st, \
            patch("app.utils.notifications.SESSION_RESULTS_MIN_ROWS", 1), \
            patch("app.utils.notifications.safe_send_photo", new_callable=AsyncMock) as m_send_photo, \
            patch("app.utils.notifications.set_cached_quali_results", new_callable=AsyncMock) as m_set_cache, \
            patch("app.utils.notifications.set_last_notified_quali_round", new_callable=AsyncMock) as m_set_notified:
        m_latest.return_value = (4, results)
        m_last.return_value = None
        m_favs.return_value = {}
        m_groups.return_value = []
        m_sched.return_value = [{"round": 4, "qualifying_status": "results_ready", "event_name": "Bahrain GP"}]
        m_driver_st.return_value = pd.DataFrame()
        m_send_photo.return_value = False
        m_set_cache.return_value = None

        await check_and_notify_quali(bot=object())

    assert m_send_photo.await_count >= 1
    assert m_set_notified.await_count == 0


@pytest.mark.asyncio
async def test_quali_retries_when_one_recipient_fails_after_another_succeeds():
    """A transient failure must not permanently lose that recipient's notification."""
    results = [{"position": 1, "driver": "VER", "name": "Max Verstappen", "best": "1:29.0", "gap": "1:29.0"}]

    async def users_side_effect(notifications_only: bool = False):
        return [
            (111, "Europe/Moscow", 60, 1),
            (222, "Europe/Moscow", 60, 1),
        ]

    with patch("app.utils.notifications.get_quali_for_round_async", new_callable=AsyncMock, return_value=(4, results)), \
            patch("app.utils.notifications.get_last_notified_quali_round", new_callable=AsyncMock, return_value=None), \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock, return_value={}), \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock, return_value=[]), \
            patch("app.utils.notifications.get_users_with_settings", side_effect=users_side_effect), \
            patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock, return_value=[{"round": 4, "qualifying_status": "results_ready", "event_name": "Bahrain GP"}]), \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock, return_value=pd.DataFrame()), \
            patch("app.utils.notifications.SESSION_RESULTS_MIN_ROWS", 1), \
            patch("app.utils.notifications.safe_send_photo", new_callable=AsyncMock, side_effect=[True, False]) as send_photo, \
            patch("app.utils.notifications.set_cached_quali_results", new_callable=AsyncMock), \
            patch("app.utils.notifications.create_f1_style_classification_image", return_value=io.BytesIO(b"image")), \
            patch("app.utils.notifications.set_last_notified_quali_round", new_callable=AsyncMock) as set_notified:
        delivered = await check_and_notify_quali(bot=object())

    assert delivered is False
    assert send_photo.await_count == 2
    set_notified.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_baseline_skips_completed_sessions_but_not_future_rounds():
    """A restart advances all result watermarks without dispatching old sessions."""
    now = datetime.now(timezone.utc)
    past = (now - timedelta(hours=49)).isoformat()
    future = (now + timedelta(hours=3)).isoformat()
    schedule = [
        {
            "round": 11,
            "event_name": "Completed GP",
            "sprint_quali_start_utc": past,
            "sprint_start_utc": past,
            "quali_start_utc": past,
            "race_start_utc": past,
        },
        {
            "round": 12,
            "event_name": "Future GP",
            "sprint_quali_start_utc": future,
            "sprint_start_utc": future,
            "quali_start_utc": future,
            "race_start_utc": future,
        },
    ]
    season = now.year

    with patch("app.utils.notifications._result_delivery_started", new_callable=AsyncMock, return_value=False), \
            patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock, return_value=schedule), \
            patch("app.utils.notifications.get_last_notified_sprint_quali_round", new_callable=AsyncMock, return_value=None), \
            patch("app.utils.notifications.get_last_notified_sprint_round", new_callable=AsyncMock, return_value=10), \
            patch("app.utils.notifications.get_last_notified_quali_round", new_callable=AsyncMock, return_value=10), \
            patch("app.utils.notifications.get_last_notified_round", new_callable=AsyncMock, return_value=10), \
            patch("app.utils.notifications.set_last_notified_sprint_quali_round", new_callable=AsyncMock) as set_sprint_quali, \
            patch("app.utils.notifications.set_last_notified_sprint_round", new_callable=AsyncMock) as set_sprint, \
            patch("app.utils.notifications.set_last_notified_quali_round", new_callable=AsyncMock) as set_quali, \
            patch("app.utils.notifications.set_last_notified_round", new_callable=AsyncMock) as set_race:
        ready = await initialize_result_notification_state()

    assert ready is True
    set_sprint_quali.assert_awaited_once_with(season, 11)
    set_sprint.assert_awaited_once_with(season, 11)
    set_quali.assert_awaited_once_with(season, 11)
    set_race.assert_awaited_once_with(season, 11)


@pytest.mark.asyncio
@pytest.mark.parametrize("previous,receipt", [(10, False), (11, False), (11, True)])
async def test_recent_results_survive_restart(monkeypatch, previous, receipt):
    from app.utils import notifications as n
    now = datetime.now(timezone.utc)
    past = (now - timedelta(hours=3)).isoformat()
    event = dict(round=11, sprint_quali_start_utc=past, sprint_start_utc=past,
                 quali_start_utc=past, race_start_utc=past)
    monkeypatch.setattr(n, 'get_season_schedule_short_async', AsyncMock(return_value=[event]))
    monkeypatch.setattr(n, '_result_delivery_started', AsyncMock(return_value=receipt))
    setters = []
    for kind in ('sprint_quali_', 'sprint_', 'quali_', ''):
        monkeypatch.setattr(n, f'get_last_notified_{kind}round', AsyncMock(return_value=previous))
        setters.append(AsyncMock())
        monkeypatch.setattr(n, f'set_last_notified_{kind}round', setters[-1])
    assert await n.initialize_result_notification_state()
    for setter in setters:
        if previous == 11 and not receipt:
            setter.assert_awaited_once_with(now.year, 10)
        else:
            setter.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_resumes_partially_queued_qualifying(db_session):
    from app.services.telegram_outbox import enqueue
    from app.utils.notifications import _result_delivery_started

    season = datetime.now(timezone.utc).year
    await enqueue(f"classification:{season}:15:20000:123", "Results", None, [(123, "UTC")],
                  (datetime.now(timezone.utc) + timedelta(hours=1)).timestamp())
    assert await _result_delivery_started("qualifying_results", season, 15)
    assert not await _result_delivery_started("sprint_qualifying_results", season, 15)
    schedule = [{"round": 15, "quali_start_utc": (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()}]
    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock, return_value=schedule), \
            patch("app.utils.notifications.get_last_notified_quali_round", new_callable=AsyncMock, return_value=14), \
            patch("app.utils.notifications.set_last_notified_quali_round", new_callable=AsyncMock) as set_quali:
        assert await initialize_result_notification_state() is True

    set_quali.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_baseline_fails_closed_when_schedule_is_unavailable():
    """No result dispatcher is enabled until startup can establish safe watermarks."""
    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock, return_value=[]), \
            patch("app.utils.notifications.set_last_notified_round", new_callable=AsyncMock) as set_race:
        ready = await initialize_result_notification_state()

    assert ready is False
    set_race.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_and_send_results_does_not_mark_round_when_rows_unparseable():
    """Если результаты пришли в неразбираемом формате, этап не помечается отправленным (нужен ретрай)."""
    now = datetime.now(timezone.utc)
    schedule = [{
        "round": 6,
        "event_name": "Imola GP",
        "race_start_utc": (now - timedelta(hours=3)).isoformat(),
    }]
    # Нет колонки Position -> rows_for_image останется пустым
    results_df = pd.DataFrame([
        {"Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 25},
    ])

    async def users_side_effect(notifications_only: bool = False):
        if notifications_only:
            return [(111, "Europe/Moscow", 60, 1)]
        return [(111, "Europe/Moscow", 60, 1)]

    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_last_notified_round", new_callable=AsyncMock) as m_last_notified, \
            patch("app.utils.notifications.get_race_results_async", new_callable=AsyncMock) as m_race_res, \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock) as m_favs, \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock) as m_groups, \
            patch("app.utils.notifications.get_users_with_settings", side_effect=users_side_effect), \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock) as m_driver_st, \
            patch("app.utils.notifications.set_last_notified_round", new_callable=AsyncMock) as m_set_notified:
        m_sched.return_value = schedule
        m_last_notified.return_value = None
        m_race_res.return_value = results_df
        m_favs.return_value = {}
        m_groups.return_value = []
        m_driver_st.return_value = pd.DataFrame()

        await check_and_send_results(bot=object())

    assert m_set_notified.await_count == 0


@pytest.mark.asyncio
async def test_check_and_notify_quali_does_not_mark_round_when_no_rows():
    """Если latest-quali временно пустая, раунд не должен считаться отправленным."""
    async def users_side_effect(notifications_only: bool = False):
        if notifications_only:
            return [(111, "Europe/Moscow", 60, 1)]
        return [(111, "Europe/Moscow", 60, 1)]

    with patch("app.utils.notifications.get_quali_for_round_async", new_callable=AsyncMock) as m_latest, \
            patch("app.utils.notifications.get_last_notified_quali_round", new_callable=AsyncMock) as m_last, \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock) as m_favs, \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock) as m_groups, \
            patch("app.utils.notifications.get_users_with_settings", side_effect=users_side_effect), \
            patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock) as m_driver_st, \
            patch("app.utils.notifications.set_cached_quali_results", new_callable=AsyncMock) as m_set_cache, \
            patch("app.utils.notifications.set_last_notified_quali_round", new_callable=AsyncMock) as m_set_notified:
        m_latest.return_value = (4, [])
        m_last.return_value = None
        m_favs.return_value = {}
        m_groups.return_value = []
        m_sched.return_value = [{"round": 4, "qualifying_status": "results_ready", "event_name": "Bahrain GP"}]
        m_driver_st.return_value = pd.DataFrame()
        m_set_cache.return_value = None

        await check_and_notify_quali(bot=object())

    assert m_set_notified.await_count == 0


@pytest.mark.asyncio
async def test_check_and_send_results_skips_empty_recipients():
    """Legacy-режим: если notifications_only пуст, пост-гоночная рассылка идёт всем пользователям."""
    now = datetime.now(timezone.utc)
    schedule = [{
        "round": 7,
        "qualifying_status": "results_ready", "event_name": "Monaco GP",
        "race_start_utc": (now - timedelta(hours=2)).isoformat(),
    }]
    results_df = pd.DataFrame([
        {"Position": 1, "Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 25},
    ])

    async def users_side_effect(notifications_only: bool = False):
        if notifications_only:
            return []
        return [(111, "Europe/Moscow", 60, 0)]

    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_last_notified_round", new_callable=AsyncMock) as m_last_notified, \
            patch("app.utils.notifications.get_race_results_async", new_callable=AsyncMock) as m_race_res, \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock) as m_favs, \
            patch("app.utils.notifications.has_web_members", new_callable=AsyncMock, return_value=False), \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock) as m_groups, \
            patch("app.utils.notifications.get_users_with_settings", side_effect=users_side_effect), \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock) as m_driver_st, \
            patch("app.utils.notifications.create_f1_style_classification_image") as m_render, \
            patch("app.utils.notifications.RACE_RESULTS_MIN_ROWS", 1), \
            patch("app.utils.notifications.set_last_notified_round", new_callable=AsyncMock) as m_set_notified, \
            patch("app.utils.notifications.safe_send_photo", new_callable=AsyncMock) as m_send_photo:
        m_sched.return_value = schedule
        m_last_notified.return_value = None
        m_race_res.return_value = results_df
        m_favs.return_value = {}
        m_groups.return_value = []
        m_driver_st.return_value = pd.DataFrame()
        m_render.return_value = io.BytesIO(b"test-image")
        m_send_photo.return_value = True

        await check_and_send_results(bot=object())

    m_send_photo.assert_not_awaited()
    assert m_set_notified.await_count == 1


@pytest.mark.asyncio
async def test_safe_send_photo_wraps_bytes_for_aiogram():
    """Сгенерированные PNG bytes преобразуются в BufferedInputFile перед Telegram API."""
    bot = AsyncMock()
    sent = await safe_send_photo(bot, 111, b"png-bytes", caption="Результаты")
    assert sent is True
    photo = bot.send_photo.await_args.kwargs["photo"]
    assert isinstance(photo, BufferedInputFile)
    assert photo.filename == "turbotears-results.png"


@pytest.mark.asyncio
async def test_race_results_wait_until_race_can_be_finished():
    """Live-позиции через 90 минут после старта не рассылаются как финальный результат."""
    now = datetime.now(timezone.utc)
    schedule = [{
        "round": 8,
        "event_name": "Spa GP",
        "race_start_utc": (now - timedelta(minutes=90)).isoformat(),
    }]
    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_last_notified_round", new_callable=AsyncMock) as m_last, \
            patch("app.utils.notifications.get_race_results_async", new_callable=AsyncMock) as m_results:
        m_sched.return_value = schedule
        m_last.return_value = None
        await check_and_send_results(bot=object())
    assert m_results.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("native,spoiler,group", [(n, s, g) for n in (False, True) for s in (False, True) for g in (False, True)])
async def test_race_results_include_spoiler_favorites_below_image(monkeypatch, native, spoiler, group):
    """Native cards preserve spoilers, group privacy and old delivery keys."""
    monkeypatch.setenv("TELEGRAM_RICH_MESSAGES", "1" if native else "0")
    monkeypatch.setattr("app.utils.notifications.web_classification", AsyncMock())
    monkeypatch.setattr("app.utils.notifications.publish_web", AsyncMock())
    now = datetime.now(timezone.utc)
    schedule = [{
        "round": 9,
        "event_name": "Monza GP",
        "race_start_utc": (now - timedelta(hours=3)).isoformat(),
    }]
    results_df = pd.DataFrame([
        {"Position": 1, "Abbreviation": "VER", "FirstName": "Max", "LastName": "Verstappen", "TeamName": "Red Bull", "Points": 25},
        {"Position": 2, "Abbreviation": "NOR", "FirstName": "Lando", "LastName": "Norris", "TeamName": "McLaren", "Points": 18},
    ])

    async def users_side_effect(notifications_only: bool = False):
        return [(111, "Europe/Moscow", 60, 1, 0, int(spoiler))]

    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_last_notified_round", new_callable=AsyncMock) as m_last, \
            patch("app.utils.notifications.get_race_results_async", new_callable=AsyncMock) as m_results, \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock) as m_favs, \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock) as m_groups, \
            patch("app.utils.notifications.get_users_with_settings", side_effect=users_side_effect), \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock) as m_standings, \
            patch("app.utils.notifications.create_f1_style_classification_image") as m_render, \
            patch("app.utils.notifications.safe_send_photo", new_callable=AsyncMock) as m_photo, \
            patch("app.utils.notifications.queued_rich_message", new_callable=AsyncMock) as m_rich, \
            patch("app.utils.notifications.safe_send_message", new_callable=AsyncMock) as m_message, \
            patch("app.utils.notifications.RACE_RESULTS_MIN_ROWS", 1), \
            patch("app.utils.notifications.set_last_notified_round", new_callable=AsyncMock) as m_set_round:
        m_sched.return_value = schedule
        m_last.return_value = None
        m_results.return_value = results_df
        m_favs.return_value = {111: {"drivers": ["VER"], "teams": ["Red Bull"]}}
        m_groups.return_value = [-100] if group else []
        m_standings.return_value = pd.DataFrame()
        m_render.return_value = io.BytesIO(b"test-image")
        m_photo.return_value = True
        m_rich.return_value = True
        m_message.return_value = True
        await check_and_send_results(bot=object())

    expected_photos = ([] if native and not spoiler else [111]) + ([-100] if group and not native else [])
    expected_rich = ([111] if native and not spoiler else []) + ([-100] if native and group else [])
    assert [call.args[1] for call in m_photo.await_args_list] == expected_photos
    assert [call.args[1] for call in m_rich.await_args_list] == expected_rich
    for sent in m_photo.await_args_list + m_rich.await_args_list:
        assert sent.kwargs["delivery_key"].startswith("race-photo:")
        keyboard = sent.kwargs["reply_markup"]
        assert keyboard.inline_keyboard[-1][0].callback_data.endswith(":9")
    if 111 in expected_photos:
        assert m_photo.await_args_list[0].kwargs["has_spoiler"] is spoiler
    assert m_render.call_count == 1
    for sent in m_rich.await_args_list:
        card = sent.args[2]
        photo = next(block for block in card.blocks if block.type == 'photo')
        assert photo.photo.media.data == b'test-image'
        assert not any(block.type == 'table' for block in card.blocks)
    favorite_texts = [call.kwargs.get('caption', '') + (call.kwargs.get('body') or '') for call in m_photo.await_args_list if call.args[1] == 111]
    favorite_texts += [str(call.args[2].model_dump()) for call in m_rich.await_args_list if call.args[1] == 111]
    assert any("Пилоты" in text and "Команды" in text for text in favorite_texts)
    assert all('spoiler' in text for text in favorite_texts)
    for sent in m_rich.await_args_list:
        blocks = sent.args[2].blocks
        if sent.args[1] == 111:
            photo_index = next(i for i, block in enumerate(blocks) if block.type == 'photo')
            assert blocks[photo_index + 1].text.type == 'spoiler'
        else:
            assert not any(getattr(getattr(block, 'text', None), 'type', None) == 'spoiler' for block in blocks)
    m_message.assert_not_awaited()
    assert m_set_round.await_count == 1


@pytest.mark.asyncio
async def test_quali_does_not_fall_back_to_users_who_opted_out(db_session):
    """An empty Telegram audience must not trigger rendering or a blanket send."""
    results = [{"position": 1, "driver": "VER", "name": "Max Verstappen", "best": "1:29.0", "gap": "1:29.0"}]

    async def users_side_effect(notifications_only: bool = False):
        if notifications_only:
            return []
        return [(111, "Europe/Moscow", 60, 0)]

    with patch("app.utils.notifications.get_quali_for_round_async", new_callable=AsyncMock) as m_latest, \
            patch("app.utils.notifications.get_last_notified_quali_round", new_callable=AsyncMock) as m_last, \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock) as m_favs, \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock) as m_groups, \
            patch("app.utils.notifications.get_users_with_settings", side_effect=users_side_effect), \
            patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as m_sched, \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock) as m_driver_st, \
            patch("app.utils.notifications.SESSION_RESULTS_MIN_ROWS", 1), \
            patch("app.utils.notifications.set_cached_quali_results", new_callable=AsyncMock), \
            patch("app.utils.notifications.create_f1_style_classification_image") as m_render, \
            patch("app.utils.notifications.set_last_notified_quali_round", new_callable=AsyncMock) as m_set_notified, \
            patch("app.utils.notifications.safe_send_photo", new_callable=AsyncMock) as m_send_photo:
        m_latest.return_value = (8, results)
        m_last.return_value = None
        m_favs.return_value = {}
        m_groups.return_value = []
        m_sched.return_value = [{"round": 8, "qualifying_status": "results_ready", "event_name": "Monaco GP"}]
        m_driver_st.return_value = pd.DataFrame()
        m_render.return_value = io.BytesIO(b"test-image")
        m_send_photo.return_value = True

        await check_and_notify_quali(bot=object())

    m_send_photo.assert_not_awaited()
    m_render.assert_not_called()
    assert m_set_notified.await_count == 1


@pytest.mark.asyncio
async def test_quali_sends_generic_image_and_separate_favorites_message(db_session):
    """Избранные после квалификации приходят отдельным сообщением, как после гонки."""
    results = [
        {"position": 1, "driver": "VER", "name": "Max Verstappen", "best": "1:44.361", "gap": "1:44.361"},
        {"position": 2, "driver": "NOR", "name": "Lando Norris", "best": "1:44.678", "gap": "+0.317"},
    ]

    async def users_side_effect(notifications_only: bool = False):
        return [(111, "Europe/Moscow", 60, 1)]

    standings = pd.DataFrame([
        {"driverCode": "VER", "constructorName": "Red Bull"},
        {"driverCode": "NOR", "constructorName": "McLaren"},
    ])
    with patch("app.utils.notifications.get_quali_for_round_async", new_callable=AsyncMock) as latest, \
            patch("app.utils.notifications.get_last_notified_quali_round", new_callable=AsyncMock) as last, \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock) as favorites, \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock) as groups, \
            patch("app.utils.notifications.get_users_with_settings", side_effect=users_side_effect), \
            patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock) as schedule, \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock) as driver_standings, \
            patch("app.utils.notifications.SESSION_RESULTS_MIN_ROWS", 1), \
            patch("app.utils.notifications.set_cached_quali_results", new_callable=AsyncMock), \
            patch("app.utils.notifications.create_f1_style_classification_image") as render, \
            patch("app.utils.notifications.safe_send_photo", new_callable=AsyncMock) as send_photo, \
            patch("app.utils.notifications.safe_send_message", new_callable=AsyncMock) as send_message, \
            patch("app.utils.notifications.set_last_notified_quali_round", new_callable=AsyncMock) as set_round:
        latest.return_value = (10, results)
        last.return_value = None
        favorites.return_value = {111: {"drivers": ["VER"], "teams": ["Red Bull"]}}
        groups.return_value = []
        schedule.return_value = [{"round": 10, "qualifying_status": "results_ready", "event_name": "Belgian Grand Prix"}]
        driver_standings.return_value = standings
        render.return_value = io.BytesIO(b"test-image")
        send_photo.return_value = True
        send_message.return_value = True

        delivered = await check_and_notify_quali(bot=object())

    assert delivered is True
    send_photo.assert_awaited_once()
    send_message.assert_awaited_once()
    favorite_text = send_message.await_args.args[2]
    assert "Квалификация" in favorite_text
    assert "VER: P1" in favorite_text
    assert "Red Bull: P1" in favorite_text
    set_round.assert_awaited_once_with(datetime.now(timezone.utc).year, 10)


@pytest.mark.asyncio
async def test_session_result_workers_are_independent_when_one_feed_fails():
    """One unavailable classification cannot block other completed-session notifications."""
    order = []

    async def sprint_quali(_bot):
        order.append("sprint_quali")
        return False

    async def sprint(_bot):
        order.append("sprint")
        return True

    with patch("app.utils.notifications.check_and_notify_sprint_quali", side_effect=sprint_quali), \
            patch("app.utils.notifications.check_and_notify_sprint", side_effect=sprint), \
            patch("app.utils.notifications.check_and_notify_quali", new_callable=AsyncMock) as quali, \
            patch("app.utils.notifications.check_and_send_results", new_callable=AsyncMock) as race, \
            patch("app.utils.notifications.check_and_notify_voting_invite", new_callable=AsyncMock) as invite, \
            patch("app.utils.notifications.check_and_notify_race_recap", new_callable=AsyncMock) as recap:
        await check_and_send_session_results(bot=object())

    assert order == ["sprint_quali", "sprint"]
    quali.assert_awaited_once()
    race.assert_awaited_once()
    invite.assert_awaited_once()
    recap.assert_awaited_once()


def test_all_result_event_bindings_are_registered():
    """Every required ingestion event has a notification handler binding."""
    from app.utils.notifications import RESULT_NOTIFICATION_HANDLERS

    assert set(RESULT_NOTIFICATION_HANDLERS) == {
        "testing_results",
        "sprint_qualifying_results",
        "sprint_results",
        "qualifying_results",
        "race_results",
        "voting_invite",
        "race_recap",
    }


def test_results_ready_status_bypasses_elapsed_time_debounce():
    """An explicit results_ready transition is eligible immediately."""
    from app.utils.notifications import _latest_finished_session

    now = datetime.now(timezone.utc)
    event = {
        "round": 7,
        "quali_start_utc": (now - timedelta(minutes=1)).isoformat(),
        "qualifying_status": "results_ready",
    }
    assert _latest_finished_session(
        [event],
        "quali_start_utc",
        60,
        "qualifying_status",
    ) == event


@pytest.mark.asyncio
@pytest.mark.parametrize("event_kind", ["sprint_qualifying", "sprint"])
async def test_completed_sprint_session_dispatches_to_mock_telegram_immediately(event_kind: str, api_client, monkeypatch):
    """Both sprint result feeds dispatch on an explicit results_ready transition."""
    from app.utils.notifications import check_and_notify_sprint, check_and_notify_sprint_quali
    from app.db import db
    from app.services.telegram_outbox import drain
    monkeypatch.setattr('app.services.telegram_outbox.db', db)
    await db.conn.execute('INSERT INTO users(telegram_id) VALUES(777)')
    await db.conn.commit()

    now = datetime.now(timezone.utc)
    schedule_key = "sprint_quali_start_utc" if event_kind == "sprint_qualifying" else "sprint_start_utc"
    status_key = "sprint_qualifying_status" if event_kind == "sprint_qualifying" else "sprint_status"
    event = {
        "round": 12,
        "event_name": "Immediate Sprint GP",
        schedule_key: (now - timedelta(minutes=1)).isoformat(),
        status_key: "results_ready",
    }
    driver_codes = ["VER", "NOR", "PIA", "LEC", "HAM", "RUS", "ALO", "SAI", "GAS", "TSU"]
    quali_rows = [
        {"position": index, "driver": code, "name": f"Driver {index}", "best": f"1:2{index}.000", "gap": f"+{index}.000"}
        for index, code in enumerate(driver_codes, start=1)
    ]
    sprint_rows = pd.DataFrame([
        {
            "Position": index,
            "Abbreviation": code,
            "FirstName": "Driver",
            "LastName": str(index),
            "TeamName": "Test Team",
            "Points": max(0, 9 - index),
        }
        for index, code in enumerate(driver_codes, start=1)
    ])
    bot = AsyncMock()
    with patch("app.utils.notifications.get_season_schedule_short_async", new_callable=AsyncMock, return_value=[event]), \
            patch("app.utils.notifications.get_last_notified_sprint_quali_round", new_callable=AsyncMock, return_value=None), \
            patch("app.utils.notifications.get_last_notified_sprint_round", new_callable=AsyncMock, return_value=None), \
            patch("app.utils.notifications.get_sprint_quali_results_async", new_callable=AsyncMock, return_value=quali_rows), \
            patch("app.utils.notifications.get_sprint_results_async", new_callable=AsyncMock, return_value=sprint_rows), \
            patch("app.utils.notifications.get_driver_standings_async", new_callable=AsyncMock, return_value=pd.DataFrame()), \
            patch("app.utils.notifications.get_users_favorites_for_notifications", new_callable=AsyncMock, return_value={}), \
            patch("app.utils.notifications.get_all_group_chats", new_callable=AsyncMock, return_value=[]), \
            patch("app.utils.notifications.get_users_with_settings", new_callable=AsyncMock, return_value=[(777, "UTC", 60, 1)]), \
            patch("app.utils.notifications.create_f1_style_classification_image", return_value=io.BytesIO(b"image")), \
            patch("app.utils.notifications.set_last_notified_sprint_quali_round", new_callable=AsyncMock), \
            patch("app.utils.notifications.set_last_notified_sprint_round", new_callable=AsyncMock):
        delivered = await (
            check_and_notify_sprint_quali(bot)
            if event_kind == "sprint_qualifying"
            else check_and_notify_sprint(bot)
        )

    assert delivered is True
    bot.send_photo.assert_not_awaited()
    await drain(bot)
    bot.send_photo.assert_awaited_once()
