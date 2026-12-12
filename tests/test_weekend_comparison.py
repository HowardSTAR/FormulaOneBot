import sqlite3
from datetime import date, datetime, timedelta

import pytest

from scripts.compare_weekends import ZONE, weekend


def test_weekend_aggregates_local_days_without_clicks_or_identifiers():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE ui_events(event_id,created,visitor_id,platform,event,action)")
    conn.execute("CREATE TABLE ui_event_devices(event_id,device_type)")
    conn.execute("CREATE TABLE posthog_outbox(event_id,sent)")
    friday = datetime(2027, 3, 12, tzinfo=ZONE)
    now = friday + timedelta(days=4)
    for idx, (offset, event, action) in enumerate([
        (-1, 'screen_view', 'schedule_open'), (0, 'screen_view', 'schedule_open'),
        (1, 'click', 'results_open'), (86400, 'screen_view', 'results_open'),
        (86401, 'guide_opened', 'screen'), (86402, 'guide_closed', 'screen'),
        (259199, 'screen_view', 'predictions_open'), (259200, 'screen_view', 'results_open'),
    ]):
        conn.execute("INSERT INTO ui_events VALUES(?,?,?,?,?,?)", (
            idx, friday.timestamp()+offset, "private-id", "telegram", event, action))
        conn.execute("INSERT INTO ui_event_devices VALUES(?, 'mobile')", (idx,))
        conn.execute("INSERT INTO posthog_outbox VALUES(?,1)", (idx,))
    result = weekend(conn, friday.date(), now)
    assert result["warnings"] == [] and 'private-id' not in str(result)
    total, segment = result["groups"]
    assert total["views"] == 3 and total["browsers"] == 1
    assert segment["platform"] == "telegram" and segment["device"] == "mobile"
    assert segment["results_views"] == segment["prediction_views"] == segment["schedule_views"] == 1
    assert segment["guide_opens"] == segment["guide_closes"] == 1
    conn.execute("DELETE FROM posthog_outbox")
    conn.execute("DELETE FROM ui_events WHERE event_id=6")
    assert len(weekend(conn, friday.date(), now)["warnings"]) == 3
    conn.execute("DROP TABLE ui_event_devices")
    assert weekend(conn, friday.date(), now)["groups"][0]["guide_opens"] is None
    assert weekend(conn, date(2026, 12, 4), now)["warnings"]
    with pytest.raises(ValueError):
        weekend(conn, friday.date(), friday)
    conn.close()
