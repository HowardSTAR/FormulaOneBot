"""Rehearse web rollout and rollback on a private PostgreSQL container without egress."""
import argparse
import subprocess
import time
from contextlib import ExitStack

from qa_stack import docker

# This probe runs inside each web container, using only the isolated loopback network.
PROBE = r"""
import asyncio, json, re, sys, time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.request import urlopen
import httpx
from app.db import db
from app.emailer import MockMailer
from app.handlers.start import cmd_start
from app.services.auth_service import AuthService
from app.services import telegram_outbox as queue

async def main():
    await db.initialize()
    try:
        msg = SimpleNamespace(chat=SimpleNamespace(type='private'), from_user=SimpleNamespace(id=777),
                              text='/start', answer=AsyncMock())
        await cmd_start(msg, AsyncMock())
        msg.answer.assert_awaited_once()
        login = dict(email='release@example.test', password='Password for QA 2027')
        if sys.argv[1] == 'seed':
            mail = MockMailer()
            auth = AuthService(db, mail)
            await auth.register(**login)
            await auth.verify_email(login['email'], str(mail.messages[-1]['code']))
            await queue.enqueue('broadcast:qa', 'QA release', None, [(777,'UTC')], time.time()+300)
        bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=7)))
        await queue.drain(bot, event_key='broadcast:qa')
        assert bot.send_message.await_count == int(sys.argv[1] == 'seed')
        assert await queue.delivery_counts('broadcast:qa') == {'sent': 1}
        with httpx.Client(base_url='http://127.0.0.1:8000') as client:
            assert client.get('/health').json()['database'] == 'ready'
            for path in ('/predictions?tab=form','/account','/next-race?season=2026&round=4'):
                html = client.get(path).raise_for_status().text
                scripts = re.findall('src="(/static/[^"]+?\\.js)"', html)
                assert scripts, path
                for script in scripts:
                    resource = client.get(script).raise_for_status()
                    assert 'javascript' in resource.headers['content-type'] and len(resource.content)>100
            client.post('/api/auth/login',json=login).raise_for_status()
            assert client.get('/api/auth/me').json()['email'] == login['email']
    finally:
        await db.close()
asyncio.run(main())
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous")
    parser.add_argument("candidate")
    args = parser.parse_args()
    with ExitStack() as stack:
        pg = docker("run", "-d", "--rm", "--network", "none", "--tmpfs", "/var/lib/postgresql/data",
                    "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_DB=tt_test",
                    "postgres:17-bookworm")
        stack.callback(docker, "stop", "-t", "2", pg)
        for _ in range(60):
            if subprocess.call(["docker", "exec", pg, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres"]) == 0:
                break
            time.sleep(.5)
        else:
            raise RuntimeError("Test PostgreSQL not ready")
        common = ["--network", "container:" + pg, "-e", "BOT_TOKEN=123456:TEST", "-e", "APP_ENV=test",
                  "-e", "AUTH_COOKIE_SECURE=false", "-e", "FRONTEND_VARIANT=new", "-e", "TT_DATABASE=postgres",
                  "-e", "EMAIL_DELIVERY_MODE=mock", "-e", "DATABASE_AUTO_MIGRATE=false"]
        configured = [*common, "-e", "TT_POSTGRES_URL=postgresql://postgres@127.0.0.1/tt_test"]
        docker("run", "--rm", *configured, args.candidate, "python", "-m", "app.migrate", "--init")

        def verify(image, step):
            cid = docker("run", "-d", "--rm", *configured, image)
            try:
                for _ in range(40):
                    probe = subprocess.run(["docker", "exec", cid, "python", "-c",
                        "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=2)"],
                        stderr=subprocess.DEVNULL, timeout=6)
                    if probe.returncode == 0:
                        break
                    time.sleep(.5)
                else:
                    raise RuntimeError("Readiness failed for " + step)
                docker("exec", cid, "python", "-c", PROBE, step)
                print(step, "OK", flush=True)
            finally:
                docker("stop", "-t", "5", cid)

        verify(args.previous, "seed")
        verify(args.candidate, "upgrade")
        failed = subprocess.run(["docker", "run", "--rm", *common, args.candidate],
                                capture_output=True, text=True, timeout=45)
        if failed.returncode == 0 or "Missing PostgreSQL configuration" not in failed.stderr:
            raise RuntimeError("Candidate did not reject missing DSN as expected")
        print("Startup without DSN rejected", flush=True)
        verify(args.previous, "rollback")


if __name__ == "__main__":
    main()
