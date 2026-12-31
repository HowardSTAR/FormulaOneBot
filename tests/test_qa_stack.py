"""Rehearsals on throwaway Docker services provisioned by scripts/qa_stack.py."""
import asyncio
import json
import math
import os
import subprocess
import sys
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from app.api import miniapp_api as api
from app.services import coins, operations, prediction_service as predictions, telegram_outbox as queue

pytestmark = pytest.mark.skipif(not os.getenv("QA_POSTGRES_CONTAINER"),
                                reason="Run with python scripts/qa_stack.py")

PICKS = dict(pole_driver="NOR", winner_driver="LEC", second_driver="VER",
             third_driver="NOR", fourth_driver="PIA", fifth_driver="HAM",
             fastest_lap_driver="PIA", first_retirement_driver="STR", safety_car=False)


async def test_peak_reads_concurrent_saves_and_one_reward(db_session, api_client, monkeypatch):
    """32, 38. Check the stored result as well as status codes under contention."""
    from app.db import get_or_create_user
    uid = await get_or_create_user(999888)
    await predictions.save_prediction_profile(uid, "QA Pilot")
    deadline = datetime.now(timezone.utc) + timedelta(minutes=2)
    monkeypatch.setattr(api, 'get_prediction_context', AsyncMock(return_value={
        "season": 2027, "round": 1, "status": "ok", "is_open": True, "deadline_utc": deadline.isoformat(),
    }))
    monkeypatch.setattr(api, 'get_prediction_drivers', AsyncMock(return_value=[
        {"code": v} for v in set(PICKS.values()) if isinstance(v, str)]))
    await queue.enqueue("load-probe", "QA", None, [(999888, "UTC")], time.time()+300)
    writer = db_session.writer
    waits = []

    @asynccontextmanager
    async def measured_writer(**kwargs):
        started = time.monotonic()
        async with writer(**kwargs) as conn:
            waits.append(time.monotonic()-started)
            yield conn

    monkeypatch.setattr(db_session, 'writer', measured_writer)

    async def request(write):
        started = time.monotonic()
        if write:
            result = await api_client.post('/api/predictions/current', json=PICKS)
        else:
            result = await api_client.get('/api/season?season=2027')
        assert result.status_code == 200, result.text[:300]
        if write:
            assert result.json()['prediction'].items() >= PICKS.items()
        else:
            assert result.json()['races']
        return time.monotonic() - started

    for parallel in (2, 20):
        waits.clear()
        latencies = []
        for _ in range(100 // parallel):
            latencies.extend(await asyncio.gather(*(request(i % 2) for i in range(parallel))))
        def pct(values, p):
            return round(1000 * sorted(values)[math.ceil(len(values)*p/100)-1], 1)
        oldest = await (await db_session.conn.execute(
            "SELECT MIN(updated) FROM telegram_deliveries WHERE status='pending'")).fetchone()
        print(f"QA peak concurrency={parallel} n={len(latencies)} errors=0 "
              f"p95_ms={pct(latencies,95)} p99_ms={pct(latencies,99)} "
              f"writer_acquire_p95_ms={pct(waits,95)} queue_age_s={time.time()-oldest[0]:.2f}")
    async def award():
        async with db_session.transaction() as conn:
            return await coins.post(conn,uid,'game','race',1,'qa-attempt')
    assert sum(await asyncio.gather(award(), award())) == 1
    assert (await coins.balance(db_session.conn, uid))['balance'] == 1
    assert (await (await db_session.conn.execute("SELECT COUNT(*) FROM race_predictions")).fetchone())[0] == 1
    saved = await predictions.get_user_prediction(uid, 2027, 1)
    assert all(saved[k] == v for k,v in PICKS.items())


async def test_redis_disconnect_and_recovery(db_session, tmp_path, monkeypatch):
    """34. Start with a real Redis hit, take the socket away, then restore it."""
    from app import f1_data
    await f1_data.init_redis_cache(os.environ['QA_REDIS_URL'])
    client = f1_data._REDIS_CLIENT
    assert client is not None
    calls = []

    @f1_data.cache_result(ttl=120, key_prefix="qa")
    async def stage(season, round_num):
        calls.append(round_num)
        return {"season":season, "round":round_num}

    try:
        first = await stage(2027,1)
        f1_data._MEMORY_CACHE.clear()
        monkeypatch.setattr(f1_data, "_fallback_cache_dir", tmp_path)
        assert await stage(2027,1) == first and calls == [1]
        second = await stage(2027,2)
        # Simulate lost connectivity without restarting or flushing any Redis server.
        from redis.asyncio import Redis
        from redis.asyncio.retry import Retry
        from redis.backoff import NoBackoff
        unavailable = Redis.from_url(os.environ['QA_REDIS_URL'], socket_timeout=.05, retry=Retry(NoBackoff(),0))
        await client.execute_command('CLIENT', 'PAUSE', 600, 'ALL')
        f1_data._REDIS_CLIENT = unavailable
        try:
            f1_data._MEMORY_CACHE.clear()
            assert await stage(2027,2) == second and calls == [1,2]
            assert await stage(2027,3) == {"season":2027,"round":3}
        finally:
            f1_data._REDIS_CLIENT = client
            await unavailable.aclose()
        assert await client.ping()
        assert await stage(2027,1) == first and calls == [1,2,3]
    finally:
        await f1_data.close_redis_cache()


async def test_worker_stops_recovers_and_never_resends(db_session, tmp_path):
    """07, 39. Real worker process and scheduler, local receipt file instead of Telegram."""
    await db_session.conn.execute("INSERT INTO users(telegram_id) VALUES(123)")
    await db_session.conn.commit()
    receipt = tmp_path / "receipt"
    code = """
import asyncio, os
from aiogram import Bot
from types import SimpleNamespace
from app.worker import run
async def capture(self, **kw):
    with open(os.environ['QA_RECEIPT'],'a') as f:
        print(kw['text'], file=f)
    return SimpleNamespace(message_id=7)
Bot.send_message = capture
asyncio.run(run(broadcast_only=True))
"""
    env = dict(os.environ, QA_RECEIPT=str(receipt), PYTHON_DOTENV_DISABLED="1", REDIS_URL="",
               DATABASE_AUTO_MIGRATE="false", BOT_TOKEN="123456:TEST", APP_ENV="test")
    for run in range(2):
        if not run:
            await queue.enqueue('broadcast:qa', 'QA message', None, [(123,'UTC')], time.time()+120)
            await queue.enqueue('broadcast:expired', 'expired', None, [(123,'UTC')], time.time()-120)
            assert (await operations.diagnostics())['deliveries']['telegram']['queued'] == 2
        started = time.time()
        process = await asyncio.create_subprocess_exec(sys.executable, "-c", code, env=env)
        try:
            async with asyncio.timeout(45):
                while True:
                    assert process.returncode is None, "Worker stopped during startup"
                    state = await operations.diagnostics()
                    drained = any(job["name"] == "telegram_outbox" and (job["last_success"] or 0) >= started
                                  for job in state["jobs"])
                    if drained and state["worker_healthy"] and not state["deliveries"]["telegram"]["queued"]:
                        break
                    await asyncio.sleep(.2)
            assert operations.worker_ready()
            assert "123456:TEST" not in json.dumps(state)
        finally:
            if process.returncode is None:
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 12)
            except TimeoutError:
                process.kill()
                await process.wait()
                raise
        assert not operations.worker_ready()
        assert receipt.read_text().splitlines() == ['QA message']
        assert await queue.delivery_counts('broadcast:expired') == {'expired':1}


async def test_restore_separate_database_with_login_and_history(db_session, monkeypatch):
    """40. Full schema pg_dump and real login in a new DB, scoped to this container."""
    import psycopg
    from app.emailer import MockMailer
    from app.services.auth_service import AuthService
    from app.postgres import dsn, require_current
    from app.migrations import TABLES

    email, password = 'restore@example.test', 'Restore this QA account 2027'
    mail = MockMailer()
    auth = AuthService(db_session, mail)
    await auth.register(email,password,display_name="Backup QA")
    uid = (await auth.verify_email(email,str(mail.messages[-1]['code']))).user["id"]
    await predictions.save_prediction_profile(uid,"Backup QA")
    await predictions.save_user_prediction(uid,2027,1,PICKS)
    image = b"QA attachment"
    async with db_session.transaction() as conn:
        await coins.post(conn, uid, 'game', 'qa', 5, 'backup')
        await conn.execute("INSERT INTO tickets(id,owner,category,touched,created) VALUES(1,?,'test',1,1)",(uid,))
        await conn.execute("INSERT INTO ticket_posts VALUES(1,1,?,0,'QA','image',?,1,'post')",(uid,image))
    def inventory(url):
        with psycopg.connect(url) as conn:
            schema, version = conn.execute('SELECT current_schema(), max(version) FROM schema_migrations').fetchone()
            rows = {t:conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in TABLES}
            return schema, version, rows
    schema, version, counts = inventory(dsn())
    assert schema.startswith("test_")
    dbname = 'restore_' + uuid.uuid4().hex
    target = psycopg.conninfo.make_conninfo(dsn(), dbname=dbname)
    prefix = ['docker','exec','-i',os.environ['QA_POSTGRES_CONTAINER']]
    created = time.monotonic()
    dump = subprocess.check_output([*prefix,'pg_dump','-U','tt_test','-Fc','-n',schema,'tt_test'],timeout=60)
    subprocess.run([*prefix,'createdb','-U','tt_test',dbname],check=True,timeout=30)
    start = time.monotonic()
    subprocess.run([*prefix,'pg_restore','-U','tt_test','-d',dbname,'--exit-on-error'],input=dump,check=True,timeout=60)
    print(f"QA restore tables={len(counts)} duration_s={time.monotonic()-start:.2f} age_s={time.monotonic()-created:.2f}")
    assert inventory(target) == (schema,version,counts)
    await db_session.close()
    with monkeypatch.context() as restored:
        restored.setenv("TT_POSTGRES_URL",target)
        await db_session.connect()
        try:
            await require_current(db_session.conn)
            assert (await auth.login(email,password)).user['id'] == uid
            assert (await predictions.get_user_prediction(uid,2027,1))['winner_driver'] == 'LEC'
            assert (await coins.balance(db_session.conn,uid))['balance'] == 5
            assert (await (await db_session.conn.execute("SELECT image FROM ticket_posts")).fetchone())[0] == image
        finally:
            await db_session.close()
