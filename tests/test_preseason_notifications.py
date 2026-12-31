"""Replay testing independently of the Grand Prix calendar and external providers."""
import datetime as dt
import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import f1_data
from app.api.web_notifications_api import inbox
from app.services import published_calendar as calendar, reminder_status, schedule_changes, telegram_outbox as outbox
from app.services import web_notifications as web
from app.utils import notifications as alerts
from tests.support import Clock, subscription
from tests.test_published_calendar import source
from tests.test_web_notifications import vapid


def test_testing_days_survive_old_snapshot_and_sync_without_renumbering_gps(tmp_path, monkeypatch):
    old = dict(calendar.official(2027))
    old.pop("testing")
    path = tmp_path / "calendar.json"
    path.write_text(json.dumps(old))
    monkeypatch.setattr(calendar, "snapshot_path", lambda _: path)
    seed = calendar.calendar(2027)
    days = calendar.testing_days(seed)
    assert [d["race_start_utc"][:10] for d in days] == [f"2027-02-{n}" for n in range(24, 28)]
    assert [e["round"] for e in calendar.races(seed)] == list(range(1, 25))
    assert len({d["round"] for d in days if d["round"] < 0}) == 4
    change = dict(year=2027, meeting_key=1309, session_name="Day 1", session_key=456,
                  date_start="2027-02-24T07:00:00Z", date_end="2027-02-24T16:00:00Z", is_cancelled=False)
    now = datetime(2027, 2, 20, tzinfo=timezone.utc)
    synced = calendar.reconcile(seed, source() + [
        change, {**change, "meeting_key": 17, "session_key": 987},
        {**change, "session_name": "Day 2", "is_cancelled": True, "date_start": None},
    ], now)
    first, second, *rest = calendar.testing_days(synced)
    assert first["session_key"] == 456 and first["race_start_utc"] == "2027-02-24T07:00:00+00:00"
    assert first["race_end_utc"] == "2027-02-24T16:00:00+00:00" and second["is_cancelled"]
    assert rest == days[2:]
    for bad in ([], [change, change], [{**change, "date_start": "junk"}], [{**change, "date_end": None}],
                [{**change, "session_key": days[2]["session_key"]}]):
        assert calendar.testing_days(calendar.reconcile(synced, source()+bad, now)) == [first, second, *rest]


@pytest.fixture
def replay(monkeypatch, tmp_path):
    monkeypatch.setattr(calendar, "snapshot_path", lambda _: tmp_path / "calendar.json")
    days = calendar.testing_days(calendar.official(2027))
    clock = Clock(datetime.fromisoformat(days[0]["race_end_utc"]))

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now

    for module in (f1_data, alerts):
        monkeypatch.setattr(module, "datetime", Frozen)
    for module in (outbox, web):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(alerts, "get_all_group_chats", AsyncMock(return_value=[]))
    common = dict(session_key=days[0]["session_key"], meeting_key=1309)
    results = [dict(common, position=i, driver_number=i, duration=seconds) for i, seconds in
               [(2, 94.798), (1, 94.669), (3, 95.190)]]
    results.append(dict(common, position=None, driver_number=4, duration=None))
    drivers = [dict(common, driver_number=i, name_acronym=code) for i, code in enumerate(("NOR", "VER", "LEC"), 1)]

    async def get(endpoint, session_key):
        assert session_key == days[0]["session_key"]
        return {"session_result": results, "drivers": drivers}[endpoint]

    monkeypatch.setattr(f1_data, "_openf1_get", AsyncMock(side_effect=get))
    return clock, days, results, drivers


@pytest.mark.parametrize("issue", ["missing", "duplicate", "untimed", "wrong_day", "unknown", "ambiguous",
                                   "bad_time", "overflow", "not_over"])
async def test_bad_or_unfinished_day_does_not_publish(replay, issue):
    clock, days, results, drivers = replay
    if issue == "missing":
        results.pop(1)
    elif issue == "duplicate":
        results[1]["driver_number"] = 2
    elif issue == "untimed":
        results[0]["duration"] = None
    elif issue == "wrong_day":
        results[1]["session_key"] = days[1]["session_key"]
    elif issue == "unknown":
        drivers.pop()
    elif issue == "ambiguous":
        drivers.append({**drivers[0], "name_acronym": "VER"})
    elif issue == "bad_time":
        results[1]["duration"] = float("nan")
    elif issue == "overflow":
        results[2]["duration"] = 1e100
    else:
        clock.advance(seconds=-1)
    frame, _ = await f1_data.get_testing_results_async(2027, 1)
    assert frame.empty
    if issue == "not_over":
        f1_data._openf1_get.assert_not_awaited()


async def test_day_result_retries_without_replaying_or_changing_gp_watermark(db_session, replay, monkeypatch, vapid):
    clock, days, results, _ = replay
    async with db_session.transaction() as conn:
        await conn.execute("""INSERT INTO users(id,telegram_id,language,notification_channel,notification_topics,results_spoiler)
            VALUES(1,101,'ru','telegram',16,0),(2,102,'en','web',16,0),(3,103,'ru','telegram',1,0),
                  (4,104,'en','telegram',16,1)""")
        await conn.execute("INSERT INTO web_notification_members VALUES(2,0),(3,0)")
        await conn.execute("INSERT INTO web_push_subscriptions(user_id,endpoint,subscription,created_at) VALUES(2,?,?,0)",
                           (subscription()["endpoint"], json.dumps(subscription())))
    clock.advance(seconds=-1)
    await alerts.check_and_notify_testing(None)
    f1_data._openf1_get.assert_not_awaited()
    clock.advance(seconds=1)
    missing = results.pop(1)
    await alerts.check_and_notify_testing(None)
    key = "testing:2027:1309:1"
    assert not await outbox.delivery_counts(key)
    results.append(missing)
    with monkeypatch.context() as offline:
        offline.setattr(alerts, "publish_web", AsyncMock(return_value=False))
        await alerts.check_and_notify_testing(None)
    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=7)))
    await outbox.drain(bot)
    assert bot.send_message.await_count == 2
    texts = {call.kwargs["chat_id"]: call.kwargs["text"] for call in bot.send_message.await_args_list}
    assert "День 1" in texts[101] and "🥇 NOR · 1:34.669" in texts[101]
    assert "Day 1" in texts[104] and "<tg-spoiler>" in texts[104]
    f1_data._openf1_get.reset_mock()
    for _ in range(2):
        await alerts.check_and_notify_testing(None)
        await outbox.drain(bot)
    assert bot.send_message.await_count == 2
    f1_data._openf1_get.assert_not_awaited()
    item, = (await inbox(before=0, user_id=2, category="results"))["items"]
    assert "Day 1" in item["title"] and "🥉 LEC · 1:35.190" in item["body"]
    assert not (await inbox(before=0, user_id=3))["items"]
    assert (await (await db_session.conn.execute("SELECT COUNT(*) FROM web_push_outbox")).fetchone())[0] == 1
    async with db_session.transaction() as conn:
        await conn.execute("UPDATE users SET results_spoiler=1 WHERE id=2")
    hidden, = (await inbox(before=0, user_id=2, category="results"))["items"]
    assert hidden["testing"] and "NOR" not in hidden["body"] and "NOR" in hidden["spoiler_body"]
    sent = []
    monkeypatch.setitem(sys.modules, "pywebpush", SimpleNamespace(
        webpush=lambda **kw: sent.append(json.loads(kw["data"])), WebPushException=Exception))
    await web.dispatch_push(not_before=0)
    assert len(sent) == 1 and sent[0]["body"] == "Results are available in the app."
    assert await alerts.get_last_notified_round(2027) is None
    assert alerts._latest_finished_race(days, clock.now) is None


async def test_repeated_reminders_and_reschedule_do_not_collide_with_gp(db_session, replay, monkeypatch):
    clock, days, _, _ = replay
    start = datetime.fromisoformat(days[0]["race_start_utc"])
    clock.now = start - timedelta(minutes=15) + timedelta(seconds=2)
    monkeypatch.setattr(web, "dispatch_push", AsyncMock())
    async with db_session.transaction() as conn:
        await conn.execute("""INSERT INTO users(id,telegram_id,language,notify_before,reminder_sessions)
            VALUES(1,101,'ru',15,4),(2,102,'en',15,2)""")
        await conn.execute("INSERT INTO web_notification_members VALUES(1,0),(2,0)")
    for _ in range(2):
        await alerts.check_and_send_notifications(None)
        with monkeypatch.context() as local:
            local.setattr(dt, "datetime", alerts.datetime)
            await web.poll_web_notifications(not_before=0)
    item, = (await inbox(before=0, user_id=1, category="reminders"))["items"]
    assert item["reminder"]["kind"] == "testing" and item["reminder"]["duration_minutes"] == 480
    assert item["testing"] and "День 1" in item["title"] and "OpenF1" in item["body"]
    assert "/race-details" not in item["url"]
    assert not (await inbox(before=0, user_id=2))["items"]
    assert not await alerts.was_reminder_sent(101, 2027, 1, False, 15)
    key = "reminder:2027:-1:race:15:101"
    assert await outbox.delivery_counts(key) == {"pending": 1}
    clock.advance(seconds=1)
    cancelled = [{**days[0], "is_cancelled": True}]
    snapshots = await schedule_changes.observe(2027, cancelled, clock.now)
    await schedule_changes.announce(2027, cancelled, snapshots, clock.now)
    await outbox.drain(AsyncMock())
    assert await outbox.delivery_counts(key) == {"cancelled": 1}
    item, = (await inbox(before=0, user_id=1, category="reminders"))["items"]
    assert item["reminder"]["cancelled"] and "тесты" in item["title"]
    change = (await inbox(before=0, user_id=1))["items"][0]
    assert change["testing"] and "отмена" in change["title"] and "День 1" in change["body"]


async def test_testing_edits_group_and_private_reminders_until_actual_end(db_session, replay, monkeypatch):
    clock, days, *_ = replay
    start = datetime.fromisoformat(days[0]["race_start_utc"])
    end = datetime.fromisoformat(days[0]["race_end_utc"])
    clock.now = start - timedelta(hours=1)
    monkeypatch.setattr(reminder_status, "utc_now", lambda: clock.now)
    monkeypatch.setattr(alerts, "get_all_group_chats", AsyncMock(return_value=[-100]))
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO users(telegram_id,language,notify_before,reminder_sessions) VALUES(101,'en',60,4)")
        await conn.execute("INSERT INTO group_chats(chat_id) VALUES(-100)")
    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=7)), edit_message_text=AsyncMock())
    await alerts.check_and_send_notifications(bot)
    await outbox.drain(bot)
    messages = {call.kwargs["chat_id"]: call.kwargs for call in bot.send_message.await_args_list}
    assert "Day 1" in messages[101]["text"] and "День 1" in messages[-100]["text"]
    assert all(not message.get("reply_markup") for message in messages.values())
    for now in (start, end - timedelta(seconds=1), end, end + timedelta(seconds=30)):
        clock.now = now
        await reminder_status.refresh_reminder_messages()
        await outbox.drain(bot)
    assert bot.send_message.await_count == 2 and bot.edit_message_text.await_count == 4
    edits = [call.kwargs for call in bot.edit_message_text.await_args_list]
    assert all(edit["message_id"] == 7 for edit in edits)
    assert any("LIVE" in edit["text"] for edit in edits[:2])
    assert any("Session complete" in edit["text"] for edit in edits[2:])
    assert any("Сессия прошла" in edit["text"] for edit in edits[2:])


@pytest.mark.parametrize("cancelled", [True, False])
async def test_last_day_is_independent_of_missing_cancelled_and_expired_days(db_session, replay, monkeypatch, cancelled):
    clock, days, results, drivers = replay
    clock.now = datetime.fromisoformat(days[3]["race_end_utc"])
    key = days[3]["session_key"]
    days[2]["is_cancelled"] = cancelled
    monkeypatch.setattr(alerts, "get_testing_schedule_async", AsyncMock(return_value=days))
    async with db_session.transaction() as conn:
        await conn.execute("INSERT INTO users(telegram_id,notification_topics) VALUES(101,16)")
    async def get(endpoint, session_key):
        if not cancelled and session_key == days[2]["session_key"]:
            return None
        assert session_key == key
        return [{**row, "session_key": key} for row in (results if endpoint == "session_result" else drivers)]
    monkeypatch.setattr(f1_data, "_openf1_get", get)
    await alerts.check_and_notify_testing(None)
    assert await outbox.delivery_counts("testing:2027:1309:4") == {"pending": 1}
    assert await alerts.get_last_notified_round(2027) is None
