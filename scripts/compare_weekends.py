"""Read-only, aggregate UI analytics for two Friday–Sunday windows in Moscow time."""
import argparse
import json
import os
import sys
import sqlite3
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Moscow")


def weekend(conn, friday, now):
    if friday.weekday() != 4:
        raise ValueError("Укажите дату пятницы")
    start = datetime.combine(friday, time.min, ZONE)
    end = start + timedelta(days=3)
    if end > now:
        raise ValueError("Уик-энд ещё не завершён")
    postgres = not isinstance(conn, sqlite3.Connection)
    devices = postgres or conn.execute("PRAGMA table_info(ui_event_devices)").fetchone()
    day = ("(to_timestamp(e.created) AT TIME ZONE 'Europe/Moscow')::date" if postgres
           else "date(e.created,'unixepoch','+3 hours')")
    marker = "%s" if postgres else "?"
    device = "COALESCE(d.device_type,'unknown')" if devices else "'unknown'"
    join = "LEFT JOIN ui_event_devices d ON d.event_id=e.event_id" if devices else ""
    rows = conn.execute(f"""
        WITH events AS (
          SELECT e.platform, {device} AS device, e.visitor_id, e.event, e.action,
                 {day} AS day, o.sent
          FROM ui_events e LEFT JOIN posthog_outbox o ON o.event_id=e.event_id
          {join}
          WHERE e.created>={marker} AND e.created<{marker} AND e.event IN
              ('screen_view','guide_opened','guide_closed','schedule_opened')
        ), segments AS (
          SELECT *, device!='unknown' AS classified FROM events
          UNION ALL SELECT 'all','all',visitor_id,event,action,day,sent,device!='unknown' FROM events
        )
        SELECT platform,device,COUNT(DISTINCT CASE WHEN event='screen_view' THEN day END) AS days,
          COUNT(DISTINCT CASE WHEN classified THEN day END) AS classified_days,
          COUNT(DISTINCT CASE WHEN event='screen_view' THEN visitor_id END) AS browsers,
          SUM(event='screen_view') AS views,
          SUM(event='screen_view' AND action='schedule_open') AS schedule_views,
          SUM(event='schedule_opened') AS schedule_expands,
          SUM(event='screen_view' AND action='results_open') AS results_views,
          SUM(event='screen_view' AND action='predictions_open') AS prediction_views,
          SUM(event='guide_opened') AS guide_opens, SUM(event='guide_closed') AS guide_closes,
          SUM(sent IS NULL) AS unconfirmed
        FROM segments GROUP BY platform,device ORDER BY platform,device
    """, (start.timestamp(), end.timestamp()))
    groups = [dict(zip((c[0] for c in rows.description), row)) for row in rows]
    warnings = []
    if not groups or groups[0]["days"] < 3:
        warnings.append("Нет событий за один или несколько дней")
    if not groups or groups[0]["classified_days"] < 3:
        warnings.append("Новая разметка не подтверждена за все три дня")
    for group in groups:
        if not group["classified_days"]:
            for key in ("schedule_views", "schedule_expands", "results_views", "prediction_views",
                        "guide_opens", "guide_closes"):
                group[key] = None
    if groups and groups[0]["unconfirmed"]:
        warnings.append("Отправка части событий не подтверждена или истёк срок хранения очереди")
    return {"friday_msk": friday.isoformat(), "warnings": warnings, "groups": groups}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fridays", type=date.fromisoformat, nargs=2)
    parser.add_argument("--db", type=Path, help="Use a specific SQLite snapshot")
    args = parser.parse_args()
    if args.fridays[0] >= args.fridays[1]:
        parser.error("Укажите две разные пятницы по порядку")
    from dotenv import load_dotenv
    load_dotenv()
    if args.db is None and (os.getenv("TT_DATABASE") == "postgres" or os.getenv("TT_POSTGRES_DSN_FILE") or os.getenv("TT_POSTGRES_URL")):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import psycopg
        from app.postgres import dsn
        conn = psycopg.connect(dsn(), options="-cdefault_transaction_read_only=on")
    else:
        path = args.db or Path(os.getenv("DATABASE_PATH", "data/bot.db"))
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        conn.execute("PRAGMA query_only=ON")
    try:
        now = datetime.now(ZONE)
        print(json.dumps([weekend(conn, day, now) for day in args.fridays], ensure_ascii=False))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
