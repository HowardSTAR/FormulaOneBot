"""Import checks use the disposable schema allocated by tests/conftest.py."""
import os
import sqlite3
from contextlib import closing

import pytest

from app.pg_transfer import TABLES, columns, prepare, snapshot, transfer, validate
from app.postgres import dsn, statement


def test_snapshot_refuses_overwrite_and_unmapped_data(tmp_path):
    original = tmp_path / 'original.db'
    copy = tmp_path / 'copy.db'
    with closing(sqlite3.connect(original)) as db:
        db.execute('CREATE TABLE unknown_data (id INTEGER PRIMARY KEY)')
        db.execute('INSERT INTO unknown_data VALUES (42)')
        db.commit()
        snapshot(original, copy)
        with pytest.raises(FileExistsError):
            snapshot(original, copy)
        with pytest.raises(RuntimeError, match='Unmapped'):
            columns(db)
    with closing(sqlite3.connect(copy)) as db:
        assert db.execute('SELECT * FROM unknown_data').fetchall() == [(42,)]


def test_parameters_are_not_expanded_inside_literals():
    query, positions, _ = statement("SELECT ?2, '?', ?1, ?2, '100%'")
    assert positions == (1, 0, 1)
    assert query == "SELECT %s, '?', %s, %s, '100%%'"


def test_missing_secret_cannot_reopen_sqlite(monkeypatch, tmp_path):
    monkeypatch.setenv('TT_DATABASE', 'postgres')
    monkeypatch.setenv('TT_POSTGRES_DSN_FILE', str(tmp_path / 'absent'))
    with pytest.raises(FileNotFoundError):
        dsn()


@pytest.mark.skipif(not os.getenv('TT_TEST_URL'), reason='Requires the isolated tt_test database')
async def test_exact_import_and_identity_high_water(tmp_path):
    from app.db import db
    path = tmp_path / 'source.db'
    await prepare(path)
    with closing(sqlite3.connect(path)) as src:
        src.execute("INSERT INTO users(id,telegram_id,display_name) VALUES(5,9000000001,?)", ("О'Коннор %?",))
        src.execute("INSERT INTO users(id,telegram_id) VALUES(75,9000000002)")
        src.execute("DELETE FROM users WHERE id=75")
        src.execute("INSERT INTO tickets(id,owner,category,touched,created) VALUES(1,5,'test',1,1)")
        blob = bytes(range(256))
        src.execute("INSERT INTO ticket_posts VALUES(1,1,5,0,'','image',?,1,'n')", (blob,))
        src.commit()
        validate(src)
        counts = transfer(src, dsn())
        assert len(counts) == len(TABLES) and counts['users'] == 1
        assert transfer(src, dsn(), verify_only=True) == counts
        with pytest.raises(RuntimeError, match='overwrite'):
            transfer(src, dsn())
        await db.initialize()
        async with db.transaction() as conn:
            assert (await (await conn.execute('SELECT image FROM ticket_posts')).fetchone())[0] == blob
            assert (await conn.execute('INSERT INTO users(telegram_id) VALUES(?)', (9000000003,))).lastrowid == 76
        with pytest.raises(RuntimeError, match='users'):
            transfer(src, dsn(), verify_only=True)


@pytest.mark.skipif(not os.getenv('TT_TEST_URL'), reason='Requires the isolated tt_test database')
async def test_failed_import_rolls_back_schema(tmp_path):
    import psycopg
    path = tmp_path / 'source.db'
    await prepare(path)
    with closing(sqlite3.connect(path)) as src:
        src.execute('ALTER TABLE users ADD COLUMN unexpected_data TEXT')
        src.commit()
        with pytest.raises(RuntimeError, match='columns differ'):
            transfer(src, dsn())
    with psycopg.connect(dsn()) as target:
        assert target.execute("SELECT to_regclass('users')").fetchone()[0] is None
