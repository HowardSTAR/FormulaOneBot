"""
Pytest fixtures for TurboTears tests.
"""
import asyncio
import os
import random
import socket
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

# Collection must also be isolated: application modules read configuration on import.
_suite_directory = tempfile.TemporaryDirectory(prefix="f1hub-tests-")
os.environ["BOT_TOKEN"] = "123456:TEST"
os.environ["REDIS_URL"] = ""
# Never inherit the local or production database via load_dotenv.
os.environ.update(TT_POSTGRES_URL="", TT_POSTGRES_DSN_FILE="", TT_DATABASE="sqlite")
os.environ["DATABASE_PATH"] = str(Path(_suite_directory.name) / "collection.db")
os.environ["EMAIL_DELIVERY_MODE"] = "mock"
os.environ["APP_ENV"] = "test"
os.environ["ADMIN_EMAIL"] = "primary-admin@example.test"
os.environ["ADMIN_TELEGRAM_ID"] = "100000001"
os.environ["ADMIN_IDS"] = "100000001"


def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", help="Run opt-in read-only external API checks")
    parser.addoption("--test-order-seed", type=int, help="Shuffle cases with a reproducible seed")
    parser.addoption("--case-notes", action="store_true", help="Print the description before each case")


def pytest_configure(config):
    if os.getenv("TT_REQUIRE_POSTGRES") == "1" and not os.getenv("TT_TEST_URL"):
        raise pytest.UsageError("Jenkins requires an isolated PostgreSQL tt_test database")
    # unittest's skipUnless is evaluated at collection, before fixtures run.
    if config.getoption('--live'):
        os.environ['RUN_LIVE_PREDICTION_APIS'] = '1'
    else:
        os.environ.pop('RUN_LIVE_PREDICTION_APIS', None)


def pytest_report_header(config):
    if os.getenv("TT_TEST_URL"):
        return "Database: PostgreSQL tt_test (isolated schemas, SQLite compatibility tests excepted)"


def pytest_collection_modifyitems(config, items):
    for item in items:
        if (item.path.name == "test_prediction_api_sources_live.py"
                and item.cls is not None
                and item.cls.__name__ == "LivePredictionApiSourcesTest"):
            item.add_marker(pytest.mark.live)
            if not config.getoption("--live"):
                item.add_marker(pytest.mark.skip(reason="External APIs require --live"))
        else:
            integration = {"api_client", "app_with_overrides", "db_session", "temp_db_path", "store", "recovery"}
            item.add_marker(pytest.mark.integration if integration.intersection(item.fixturenames) else pytest.mark.unit)
    seed = config.getoption("--test-order-seed")
    if seed is not None:
        random.Random(seed).shuffle(items)


@pytest.fixture(autouse=True)
def offline_network(request, monkeypatch):
    """Default suites cannot contact external services, even from an unmocked fallback."""
    if request.node.get_closest_marker("live") and request.config.getoption("--live"):
        monkeypatch.setenv("RUN_LIVE_PREDICTION_APIS", "1")
        yield
        return
    import aiohttp
    import requests
    attempts = []
    def reject():
        attempts.append(request.node.nodeid)
        raise AssertionError(f"Unmocked external connection in {request.node.nodeid}; mock the transport")
    http_request = aiohttp.ClientSession._request
    async def guarded_http(client, method, url, **kwargs):
        if urlsplit(str(url)).hostname in {"127.0.0.1", "::1", "localhost"}:
            return await http_request(client, method, url, **kwargs)
        reject()
    sync_request = requests.Session.request
    def guarded_sync(client, method, url, **kwargs):
        if urlsplit(str(url)).hostname in {"127.0.0.1", "::1", "localhost"}:
            return sync_request(client, method, url, **kwargs)
        reject()
    connect = socket.socket.connect
    def guarded_connect(client, address):
        # Event loops use local sockets internally; ASGI requests use no sockets.
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1", "localhost"}:
            return connect(client, address)
        reject()
    monkeypatch.setattr(aiohttp.ClientSession, "_request", guarded_http)
    monkeypatch.setattr(requests.Session, "request", guarded_sync)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    yield
    assert not attempts, "An external connection was attempted and swallowed; mock the dependency explicitly"


@pytest_asyncio.fixture(autouse=True)
async def isolated_application_state(tmp_path, tmp_path_factory, monkeypatch, request):
    """Each case gets a fresh shared DB path and F1 cache, even without an API fixture."""
    from app.db import db
    from app import f1_data
    await db.close()
    # Contended asyncio locks bind to the event loop of the current test.
    monkeypatch.setattr(db, "write_lock", asyncio.Lock())
    monkeypatch.setattr(db, "_connection_lock", asyncio.Lock())
    original_path = db.db_path
    db.db_path = tmp_path / "application.db"
    monkeypatch.setenv("DATABASE_PATH", str(db.db_path))
    url = None if request.node.get_closest_marker("sqlite") else os.environ.get("TT_TEST_URL")
    if url:
        import psycopg
        import uuid
        from app.pg_transfer import prepare, DDL, IDENTITIES, columns
        from contextlib import closing
        import sqlite3
        if psycopg.conninfo.conninfo_to_dict(url).get('dbname') != 'tt_test':
            raise RuntimeError("Only a dedicated tt_test database may run integration tests")
        template = Path(_suite_directory.name) / "baseline.db"
        if not template.exists():
            await prepare(template)
        schema = 'test_' + uuid.uuid4().hex
        with psycopg.connect(url) as admin:
            admin.execute(f'CREATE SCHEMA {schema}')
        async def initialize(database):
            from app.postgres import dsn
            from psycopg import sql
            with psycopg.connect(dsn()) as target:
                if target.execute("SELECT to_regclass('schema_migrations')").fetchone()[0]:
                    return
                target.execute(DDL)
                with closing(sqlite3.connect(template)) as source:
                    for table, names in columns(source).items():
                        rows = list(source.execute(f'SELECT * FROM "{table}"'))
                        if rows:
                            with target.cursor().copy(sql.SQL('COPY {} FROM STDIN').format(sql.Identifier(table))) as batch:
                                for row in rows:
                                    batch.write_row(row)
                            if table in IDENTITIES:
                                target.execute("SELECT setval(pg_get_serial_sequence(%s,%s),%s)",
                                               (table,IDENTITIES[table],max(row[0] for row in rows)))
        monkeypatch.setattr("app.pg_transfer.migrate_postgres", initialize)
        monkeypatch.setenv("TT_POSTGRES_URL", psycopg.conninfo.make_conninfo(url, options=f"-csearch_path={schema}"))
        assert db.postgres, "PostgreSQL fixture unexpectedly selected SQLite"
    cache = tmp_path_factory.mktemp("f1-cache")
    monkeypatch.setattr(f1_data, "_fallback_cache_dir", cache)
    monkeypatch.setattr(f1_data, "_MEMORY_CACHE", OrderedDict())
    monkeypatch.setattr(f1_data, "_REDIS_CLIENT", None)
    try:
        yield
    finally:
        await db.close()
        db.db_path = original_path
        if url:
            with psycopg.connect(url) as admin:
                admin.execute(f'DROP SCHEMA {schema} CASCADE')


@pytest_asyncio.fixture
async def db_session(isolated_application_state):
    from app.db import db
    await db.connect()
    await db.init_tables()
    return db


@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def close_shared_database_after_suite():
    """Release the application's shared SQLite worker before pytest exits."""
    yield
    from app.db import db

    await db.close()
    _suite_directory.cleanup()


def _test_description(item: pytest.Item) -> str:
    """Human-readable test description from docstring or function name."""
    obj = getattr(item, "obj", None)
    doc: Optional[str] = getattr(obj, "__doc__", None) if obj else None
    if doc:
        first_line = doc.strip().splitlines()[0].strip()
        if first_line:
            return first_line
    return item.name.replace("_", " ")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Print what each test validates before execution."""
    if not item.config.getoption("--case-notes"):
        return
    tr = item.config.pluginmanager.getplugin("terminalreporter")
    if tr is None:
        return
    tr.write_line(f"[CHECK] {item.nodeid} -> {_test_description(item)}")


@pytest_asyncio.fixture
async def temp_db_path(tmp_path):
    """Временная БД для изолированных тестов."""
    return tmp_path / "isolated.db"


@pytest_asyncio.fixture
async def app_with_overrides(db_session):
    """
    FastAPI app с переопределёнными зависимостями для тестов:
    - get_current_user_id всегда возвращает тестовый user_id
    - Redis/DB можно мокировать
    """
    from app.api.miniapp_api import (
        get_current_user_id,
        get_optional_user_id,
        get_prediction_user_id,
        get_optional_voter_id,
        web_app,
    )
    from app.db import get_or_create_user

    async def fake_get_current_user_id():
        return 999888

    prediction_user_id = await get_or_create_user(999888)

    original_overrides = web_app.dependency_overrides.copy()
    web_app.dependency_overrides[get_current_user_id] = fake_get_current_user_id
    web_app.dependency_overrides[get_optional_user_id] = fake_get_current_user_id

    async def fake_get_prediction_user_id():
        return prediction_user_id

    web_app.dependency_overrides[get_prediction_user_id] = fake_get_prediction_user_id
    web_app.dependency_overrides[get_optional_voter_id] = fake_get_prediction_user_id

    try:
        yield web_app
    finally:
        web_app.dependency_overrides.clear()
        web_app.dependency_overrides.update(original_overrides)


@pytest_asyncio.fixture
async def api_client(app_with_overrides):
    """HTTP клиент для тестирования API."""
    transport = ASGITransport(app=app_with_overrides)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        timeout=30.0,
    ) as client:
        yield client


@pytest.fixture
def sample_driver_standings_df():
    """Пример DataFrame для тестов standings."""
    import pandas as pd

    return pd.DataFrame([
        {"position": 1, "points": 100, "driverCode": "VER", "givenName": "Max", "familyName": "Verstappen", "constructorId": "red_bull", "constructorName": "Red Bull", "driverId": "verstappen", "permanentNumber": "1"},
        {"position": 2, "points": 85, "driverCode": "NOR", "givenName": "Lando", "familyName": "Norris", "constructorId": "mclaren", "constructorName": "McLaren", "driverId": "norris", "permanentNumber": "4"},
    ])


@pytest.fixture
def sample_constructor_standings_df():
    """Пример DataFrame для тестов constructors."""
    import pandas as pd

    return pd.DataFrame([
        {"position": 1, "points": 180, "constructorId": "red_bull", "constructorName": "Red Bull"},
        {"position": 2, "points": 150, "constructorId": "mclaren", "constructorName": "McLaren"},
    ])


@pytest.fixture
def sample_schedule():
    """Пример расписания сезона."""
    return [
        {"round": 1, "date": "2024-03-02", "event_name": "Bahrain Grand Prix", "country": "Bahrain", "location": "Sakhir", "race_start_utc": "2024-03-02T15:00:00+00:00"},
        {"round": 2, "date": "2024-03-09", "event_name": "Saudi Arabian Grand Prix", "country": "Saudi Arabia", "location": "Jeddah", "race_start_utc": "2024-03-09T17:00:00+00:00"},
    ]


@pytest.fixture
def completed_rounds(monkeypatch):
    from unittest.mock import AsyncMock
    import pandas as pd
    from app.api import miniapp_api as api
    schedule = [{"round": n, "race_start_utc": "2024-01-01T10:00:00Z"} for n in (1, 3, 18)]
    monkeypatch.setattr(api, "get_season_schedule_short_async", AsyncMock(return_value=schedule))
    monkeypatch.setattr(api, "get_race_results_async", AsyncMock(return_value=pd.DataFrame({"Abbreviation": ["NOR"]})))
    return schedule
