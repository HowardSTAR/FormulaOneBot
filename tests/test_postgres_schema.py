import pytest
import psycopg

from app.migrations import TABLES, initialize_empty
from app.postgres import dsn, statement


def test_parameters_are_not_expanded_inside_literals():
    query, positions, _ = statement("SELECT ?2, '?', ?1, ?2, '100%'")
    assert positions == (1, 0, 1)
    assert query == "SELECT %s, '?', %s, %s, '100%%'"


def test_missing_secret_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv('TT_DATABASE', 'postgres')
    monkeypatch.setenv('TT_POSTGRES_DSN_FILE', str(tmp_path / 'absent'))
    with pytest.raises(FileNotFoundError):
        dsn()


def test_missing_dsn_rejected(monkeypatch):
    monkeypatch.delenv("TT_POSTGRES_URL")
    monkeypatch.delenv("TT_POSTGRES_DSN_FILE")
    with pytest.raises(RuntimeError, match="PostgreSQL"):
        dsn()


def test_initialize_empty_is_atomic_and_refuses_existing_tables(monkeypatch):
    from app import migrations
    url = dsn()
    with monkeypatch.context() as broken:
        broken.setattr(migrations, "DDL", migrations.DDL + " SELECT 1/0;")
        with pytest.raises(psycopg.errors.DivisionByZero):
            initialize_empty(url)
    initialize_empty(url)
    with pytest.raises(RuntimeError, match="overwrite"):
        initialize_empty(url)
    with psycopg.connect(url) as conn:
        actual = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema()")
        assert {row[0] for row in actual} == set(TABLES)
        count = conn.execute("SELECT count(*) FROM tt_items").fetchone()[0]
        assert count == len(migrations.INITIAL_ITEMS) + len(migrations.OPENING_COLLECTION)
        row = conn.execute("INSERT INTO tt_items(category,name,english,color,rarity,price) "
                           "VALUES('title','test','test','red','common',5) RETURNING id").fetchone()
        assert row[0] == count + 1
