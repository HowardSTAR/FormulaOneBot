"""Install the PostgreSQL baseline only on an explicitly selected empty schema."""
import json
import re
from pathlib import Path

import psycopg

from app.migrations.coins import DEFAULTS
from app.migrations.collections import OPENING_COLLECTION
from app.migrations.shop import INITIAL_ITEMS
from app.postgres import require_current

LATEST_VERSION = 13
BETS = Path(__file__).with_name("013_prediction_bets.sql").read_text(encoding="utf-8")
DDL = Path(__file__).with_name("postgres.sql").read_text(encoding="utf-8")
DDL += "\n" + BETS
TABLES = tuple(re.findall(r"^CREATE TABLE (\w+)", DDL, re.M))


def initialize_empty(url: str):
    """DDL and initial reference data are published in one transaction."""
    from app.services.recap_news import FEEDS

    with psycopg.connect(url) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(724126482)")
        if not conn.execute("SELECT current_schema()").fetchone()[0]:
            raise RuntimeError("Missing PostgreSQL schema")
        if conn.execute("SELECT 1 FROM pg_tables WHERE schemaname=current_schema()").fetchone():
            raise RuntimeError("Refusing to overwrite an existing PostgreSQL schema")
        conn.execute(DDL)
        conn.execute("INSERT INTO schema_migrations SELECT n,extract(epoch FROM now()) "
                     "FROM generate_series(1,%s) AS n", (LATEST_VERSION,))
        conn.execute("INSERT INTO oauth_tracking(started) VALUES(unixepoch())")
        conn.execute("INSERT INTO oauth_request_tracking(started) VALUES(unixepoch())")
        conn.execute("INSERT INTO tt_policy(rules) VALUES(%s)", (json.dumps(DEFAULTS),))
        conn.execute("INSERT INTO tt_collections VALUES('paddock-1')")
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO recap_news_sources(source_id, enabled) VALUES(%s,%s)",
                            [(feed.id, int(feed.enabled_by_default)) for feed in FEEDS])
            cur.executemany("INSERT INTO tt_items(category,name,english,color,rarity,price) "
                            "VALUES(%s,%s,%s,%s,%s,%s)", [*INITIAL_ITEMS, *OPENING_COLLECTION])


def upgrade(url: str):
    with psycopg.connect(url) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(724126482)")
        version = conn.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
        if version == 12:
            conn.execute(BETS)
            conn.execute("INSERT INTO schema_migrations VALUES(13,extract(epoch FROM now()))")
        elif version != LATEST_VERSION:
            raise RuntimeError("Expected PostgreSQL schema version 12 or 13")
