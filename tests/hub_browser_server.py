"""Isolated API fixture for scripts/check-hub.cjs. Run from repository root with PYTHONPATH=."""

import os
import tempfile
from contextlib import asynccontextmanager

temp = tempfile.TemporaryDirectory()
os.environ.update(
    DATABASE_PATH=temp.name + "/qa.db",
    APP_ENV="test",
    TT_DATABASE="sqlite", TT_POSTGRES_URL="", TT_POSTGRES_DSN_FILE="",
    BOT_TOKEN="123456:TEST",
    REDIS_URL="",
    ADMIN_TELEGRAM_ID="11222",
    ADMIN_EMAIL="qa@example.test",
)
import uvicorn
from fastapi import FastAPI, Response

from app.api.hub_api import (
    AdminContext,
    require_admin_session,
    require_hybrid_user_id,
    router,
)
from app.db import db
from app.services import coins
from app.services import prediction_service as ps
from app.services.profile_avatar import render


async def roster(season):
    return [
        {"code": "NOR", "name": "Lando Norris", "constructorName": "McLaren"},
        {"code": "LEC", "name": "Charles Leclerc", "constructorName": "Ferrari"},
    ]


ps.get_prediction_drivers = roster


@asynccontextmanager
async def lifespan(_app):
    await db.connect()
    try:
        await db.init_tables()
        async with db.transaction() as conn:
            await conn.execute(
                "INSERT INTO users(id,telegram_id,role,display_name) VALUES(1,11111,'admin','Alex')"
            )
            await coins.post(conn, 1, 'event', 'test', 500, 'fixture')
        yield
    finally:
        await db.close()


app = FastAPI(lifespan=lifespan)
assert db.db_path.parent.samefile(temp.name)
app.include_router(router)


@app.get("/avatar")
def avatar():
    return Response(render(), media_type="image/png")


app.dependency_overrides[require_hybrid_user_id] = lambda: 1
app.dependency_overrides[require_admin_session] = lambda: AdminContext(id=1, role="admin")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=5211, access_log=False)
