"""Loopback-only Playwright server. Real FastAPI, throwaway accounts, no external I/O."""
import os
from contextlib import ExitStack
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def serve(directory, port, url, bundle):
    origin = f"http://127.0.0.1:{port}"
    # Do not inherit credentials, DSNs or provider settings from a developer's shell.
    for key in list(os.environ):
        if key not in {"PATH", "HOME", "USER", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "LANG", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG"}:
            del os.environ[key]
    os.environ.update(PYTHON_DOTENV_DISABLED="1", APP_ENV="test", BOT_TOKEN="123456:TEST",
                      APP_DATA_DIR=str(directory), TT_POSTGRES_URL=url,
                      EMAIL_DELIVERY_MODE="mock", FRONTEND_VARIANT="new", WEB_ORIGINS=origin,
                      PUBLIC_WEB_URL=origin, AUTH_COOKIE_SECURE="false", TELEGRAM_BOT_USERNAME="qa_bot")

    from app.migrations import initialize_empty
    initialize_empty(url)

    def block_outbound(*_args):
        raise RuntimeError("QA server cannot connect to external services")

    socket.socket.connect = block_outbound
    socket.socket.connect_ex = block_outbound
    import uvicorn
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import FileResponse, JSONResponse, Response
    from fastapi.staticfiles import StaticFiles
    from app.api import miniapp_api as api, auth_api
    from app import f1_data
    from app.emailer import MockMailer
    from app.services import prediction_service, championship
    from app.services.auth_service import AuthService

    mailer = MockMailer()
    auth = AuthService(api.db, mailer)
    auth_api.get_auth_service = lambda: auth
    now = datetime.now(timezone.utc)
    event = dict(round=4, event_name="Monaco Grand Prix", location="Monaco", country="Monaco",
                 practice1_start_utc=(now - timedelta(days=1)).isoformat(),
                 quali_start_utc=(now + timedelta(hours=4)).isoformat(),
                 race_start_utc=(now + timedelta(days=1)).isoformat())
    prediction_service.get_season_schedule_short_async = AsyncMock(return_value=[event])
    api.get_season_schedule_short_async = prediction_service.get_season_schedule_short_async
    f1_data.get_season_schedule_short_async = prediction_service.get_season_schedule_short_async
    # Local archive fixture spans midnight and the US daylight-saving transition.
    def sessions(*args):
        return [dict(name=name, utc_iso=f"2026-03-08T{hour:02d}:30:00Z")
                for name, hour in (("Practice 1", 4), ("Qualifying", 6), ("Race", 7))]

    f1_data.get_weekend_schedule = api.get_weekend_schedule = sessions
    api.get_event_details_async = AsyncMock(side_effect=lambda season, number: {
        **event, "season": season, "round": number, "sessions": sessions(),
        "race_start_utc": sessions()[-1]["utc_iso"]})
    f1_data._fallback_cache_dir = directory
    f1_data.fastf1.Cache.enable_cache(directory)
    api.get_prediction_drivers = AsyncMock(return_value=[
        dict(code=code, name=name, constructorName="QA Racing") for code, name in
        zip(("NOR", "PIA", "VER", "LEC", "HAM", "STR"),
            ("Lando Norris", "Oscar Piastri", "Max Verstappen", "Charles Leclerc", "Lewis Hamilton", "Lance Stroll"))
    ])
    championship.get_championship_context = AsyncMock(return_value={"status": "not_applicable"})
    site = FastAPI(lifespan=api.lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @site.post("/__qa/account")
    async def account():
        # One independent account per scenario, including retries and repeat-each.
        import secrets
        code = secrets.randbelow(900_000_000) + 100_000_000
        email = f"pilot{code}@example.test"
        password = "Local racing password 503"
        name = f"Pilot {code}"
        await auth.register(email, password, display_name=name, favorite_drivers=["NOR"])
        message = next(m for m in reversed(mailer.messages) if m["email"] == email)
        session = await auth.verify_email(email, str(message["code"]))
        await api.save_prediction_profile(session.user["id"], name)
        return dict(email=email, password=password, name=name, telegram=code)

    @site.post("/__qa/link/{telegram_id}")
    async def link(telegram_id: int):
        return await auth_api.get_link_service().create_bot_code(telegram_id)

    # Serve only the newly built bundle. Never fall through to a local dev server.
    files = StaticFiles(directory=bundle)

    offline = {
        "/api/next-race": {"status": "season_finished"},
        "/api/latest-result": {"season": 2026, "round": None, "session": None},
        "/api/seasons": {"current": 2026, "latest": 2027},
        "/api/drivers": {"drivers": []},
        "/api/constructors": {"constructors": []},
        "/api/season": {"races": []},
        "/api/circuit-profile": {"profile": None},
        "/api/hub/features": {"tracks": True},
        **{f"/api/{kind}-results": {"season": 2026, "round": None, "results": []}
           for kind in ("practice", "quali", "sprint", "sprint-quali", "race")},
    }

    @site.get("/{path:path}")
    async def page(path: str, request: Request):
        if not path or "." not in path.rsplit("/", 1)[-1]:
            return FileResponse(bundle / "index.html", headers={
                "Content-Security-Policy": "default-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                                           "script-src 'self' 'unsafe-inline'; connect-src 'self' blob: data:"})
        if ".." in path.split("/"):
            raise HTTPException(404)
        response = await files.get_response(path, request.scope)
        if path.startswith("static/") and "-" in path.rsplit("/", 1)[-1]:
            response.headers["Cache-Control"] = "public, max-age=3600"
        return response

    # Separate test clients retain independent, real IP quotas on the same ASGI server.
    clients = {b"chromium": "192.0.2.1", b"webkit": "192.0.2.2", b"chrome": "192.0.2.3"}

    async def application(scope, receive, send):
        project = dict(scope.get("headers", ())).get(b"x-qa-browser")
        if project in clients:
            scope = {**scope, "client": (clients[project], scope["client"][1])}
        path = scope.get("path", "")
        if scope.get("method") == "GET":
            if path in offline:
                return await JSONResponse(offline[path])(scope, receive, send)
            if path in {"/api/pilot-portrait", "/api/team-logo", "/api/car-image"}:
                icon = Response('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"/>',
                                media_type="image/svg+xml")
                return await icon(scope, receive, send)
        target = api.web_app if path.startswith("/api/") or path == "/health" else site
        await target(scope, receive, send)

    uvicorn.run(application, host="127.0.0.1", port=port, loop="asyncio",
                proxy_headers=False, access_log=False, log_level="warning")


if __name__ == "__main__" and sys.argv[1:] == ["--candidate"]:
    # Jenkins supplies the candidate image and an isolated PostgreSQL network.
    # Never accept a deployment DSN, rebuild the bundle or access the Docker socket.
    with tempfile.TemporaryDirectory(prefix="tt-e2e-") as tmp:
        serve(Path(tmp), 4189, "postgresql://tt_test@127.0.0.1:5432/tt_test", ROOT / "front/dist")
elif __name__ == "__main__":
    from scripts.qa_stack import exit_on_termination, start_postgres
    exit_on_termination()
    with tempfile.TemporaryDirectory(prefix="tt-e2e-") as tmp:
        subprocess.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(Path(tmp) / "web"),
                        "--logLevel", "error"], cwd=ROOT / "front", check=True, env={**os.environ, "VITE_API_URL": ""})
        with ExitStack() as stack:
            _, url = start_postgres(stack)
            serve(Path(tmp), int(sys.argv[1]), url, Path(tmp) / "web")
