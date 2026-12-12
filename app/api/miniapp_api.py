import asyncio
import hashlib
import io
import json
import math
import os
import unicodedata
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Literal, Optional, List

import pandas as pd
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from app.security import SecurityHeadersMiddleware, validate_production_security
from app.api.validation_messages import validation_message
from pydantic import BaseModel, Field, model_validator, field_validator
from app.race_rules import SUPPORTED_TRACK_IDS, validate_race_path
from app.team_identity import RED_BULL_ALIASES, RED_BULL_NAME, favorite_team_name

# run_web.py imports this module directly, so load local configuration before
# app.db and authentication services read environment variables.
load_dotenv()

from app.db import (
    db,
    get_favorite_drivers, get_favorite_teams,
    get_favorites_for_user_id, toggle_favorite_team as toggle_saved_team,
    get_user_settings, update_user_setting, get_or_create_user,
    save_race_vote_for_user_id, save_driver_vote_for_user_id, get_votes_for_user_id, get_race_vote_stats, get_driver_vote_stats,
    get_driver_vote_round_winners,
    get_reaction_profile, upsert_reaction_profile,
    start_game_attempt, save_reaction_score, get_reaction_leaderboard,
    save_race_game_score, get_race_game_leaderboard, get_race_game_ghost,
    save_reflex_grid_score, get_reflex_grid_leaderboard,
)
from app.services.language import Language, get_language, set_language
from app.api.auth_api import (
    get_optional_hybrid_telegram_id as get_optional_user_id,
    require_hybrid_telegram_id as get_current_user_id,
    require_hybrid_user_id as get_prediction_user_id,
    get_optional_hybrid_user_id as get_optional_voter_id,
    router as auth_router,
)
from app.api.admin_api import router as admin_router
from app.api.admin_tools_api import router as admin_tools_router
from app.api.prediction_analytics_api import router as prediction_analytics_router
from app.api.site_analytics import router as site_analytics_router
from app.api.f1_insights_api import router as f1_insights_router
from app.api.engagement_api import router as engagement_router, public_router as engagement_public_router
from app.api.web_notifications_api import router as web_notifications_router
from app.api.calendar_api import router as calendar_router
from app.api.weekend_api import router as weekend_router
from app.f1_data import (
    points_for_race_position,
    get_season_schedule_short_async,
    get_weekend_schedule,
    get_driver_standings_async,
    get_constructor_standings_async,
    get_driver_details_async,
    get_constructor_details_async,
    sort_standings_zero_last,
    _get_latest_quali_async,
    get_quali_for_round_async,
    get_race_results_async,
    get_sprint_results_async,
    get_practice_results_async,
    get_sprint_quali_results_async,
    get_event_details_async,
    get_cached_quali_results,
    set_cached_quali_results,
    get_season_schedule_short,
)
from app.services.race_schedule import (
    build_next_race_payload, last_completed_race, latest_started_weekend_round, parse_utc_iso,
)
from app.services.admin_feedback_service import send_admin_feedback
from app.services.prediction_service import (
    PREDICTION_FIELDS,
    PREDICTION_SCORING_RULES,
    get_prediction_context,
    get_prediction_drivers,
    get_prediction_leaderboard,
    get_prediction_profile,
    get_user_prediction,
    save_prediction_profile,
    save_user_prediction,
)
from app.utils.default import DRIVER_CODE_TO_FILE
from app.utils.image_render import _get_team_logo, get_car_image_path
from app.utils.portrait_render import render_compact_portrait_webp, render_head_crop_png_bytes

# --- Настройка путей ---
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent.parent
WEB_DIR_LEGACY = PROJECT_ROOT / "web" / "app"
# Images contain both shells; the public service defaults to the frozen UI.
# Local development without a legacy build continues to use front/dist.
FRONT_DIR = PROJECT_ROOT / "front" / "dist"
if os.getenv("FRONTEND_VARIANT", "legacy") == "legacy":
    frozen_front = PROJECT_ROOT / "front" / "legacy-dist"
    if frozen_front.exists():
        FRONT_DIR = frozen_front
# Используем React SPA (front) если собран, иначе web/app
WEB_DIR = FRONT_DIR if FRONT_DIR.exists() else WEB_DIR_LEGACY
STATIC_DIR = WEB_DIR / "static"
ASSETS_DIR = PROJECT_ROOT / "app" / "assets"

# --- Инициализация приложения ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_production_security()
    from app.f1_data import init_redis_cache, close_redis_cache
    await db.initialize()
    redis_url = os.getenv("REDIS_URL")
    if redis_url:
        await init_redis_cache(redis_url)
    try:
        yield
    finally:
        try:
            await db.close()
        finally:
            await close_redis_cache()


web_app = FastAPI(
    title="TurboTears API",
    description="API независимого некоммерческого сервиса данных об автоспорте.",
    lifespan=lifespan,
)

web_origins = [
    origin.strip()
    for origin in os.getenv(
        "WEB_ORIGINS",
        "http://127.0.0.1:5173,http://localhost:5173",
    ).split(",")
    if origin.strip()
]

web_app.add_middleware(
    CORSMiddleware,
    allow_origins=web_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
web_app.add_middleware(SecurityHeadersMiddleware)


@web_app.exception_handler(RequestValidationError)
async def safe_validation_error(request: Request, exc: RequestValidationError):
    # FastAPI's default includes raw input, including password/token values.
    errors = [{"loc": item["loc"], "type": item["type"], "msg": validation_message(item)} for item in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})

web_app.include_router(auth_router)
from app.api.boosty_api import router as boosty_router
web_app.include_router(boosty_router)
from app.api.user_profiles_api import router as user_profiles_router
web_app.include_router(user_profiles_router)
web_app.include_router(admin_router)
web_app.include_router(admin_tools_router)
web_app.include_router(prediction_analytics_router)
web_app.include_router(web_notifications_router)
web_app.include_router(calendar_router)
web_app.include_router(weekend_router)
web_app.include_router(f1_insights_router)
web_app.include_router(engagement_router)
web_app.include_router(engagement_public_router)


@web_app.get("/health", include_in_schema=False)
async def healthcheck():
    """Container/load-balancer readiness probe with a real SQLite check."""
    if db.conn is None:
        raise HTTPException(status_code=503, detail="database_not_ready")
    try:
        async with db.conn.execute("SELECT 1") as cursor:
            await cursor.fetchone()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database_unavailable") from exc
    return {"status": "ok", "database": "ready"}

if STATIC_DIR.exists():
    web_app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
if ASSETS_DIR.exists():
    web_app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")

# --- МОДЕЛИ ДАННЫХ ---
web_app.include_router(site_analytics_router)

class NextRaceResponse(BaseModel):
    status: str
    season: int
    round: Optional[int] = None
    event_name: Optional[str] = None
    is_cancelled: Optional[bool] = False
    country: Optional[str] = None
    location: Optional[str] = None
    date: Optional[str] = None
    utc: Optional[str] = None
    local: Optional[str] = None
    fmt_date: Optional[str] = None
    race_start_utc: Optional[str] = None
    next_session_name: Optional[str] = None
    next_session_iso: Optional[str] = None


class SessionItem(BaseModel):
    name: str
    utc_iso: Optional[str] = None
    utc: Optional[str] = None
    local: Optional[str] = None


class ScheduleResponse(BaseModel):
    sessions: List[SessionItem]


class FavoriteItem(BaseModel):
    id: str


class SettingsRequest(BaseModel):
    timezone: str
    notify_before: int
    notifications_enabled: bool = False
    reminder_sessions: Optional[int] = Field(default=None, ge=0, le=31, strict=True)
    results_spoiler: Optional[bool] = None
    notification_topics: Optional[int] = Field(default=None, ge=0, le=31, strict=True)
    notification_channel: Literal["telegram", "web", "inbox"] | None = None
    race_recap_enabled: Optional[bool] = Field(default=None, strict=True)
    notify_before_minutes: Optional[List[int]] = Field(default=None, max_length=5)

    @field_validator("notify_before_minutes", mode="before")
    @classmethod
    def validate_intervals(cls, value):
        if value is not None:
            from app.session_reminders import interval_mask, reminder_intervals
            return reminder_intervals(interval_mask(value))
        return value


class CompanionRequest(BaseModel):
    interest: Literal["weekend", "predictions", "guide", "skipped"] | None = None
    channel: Literal["telegram", "web", "inbox"] | None = None
    topics: int | None = Field(default=None, ge=0, le=31, strict=True)
    sessions: int | None = Field(default=None, ge=0, le=31, strict=True)
    sound: bool | None = Field(default=None, strict=True)


class PredictionProfileRequest(BaseModel):
    display_name: str


class PredictionRequest(BaseModel):
    sprint_pole_driver: Optional[str] = None
    sprint_winner_driver: Optional[str] = None
    pole_driver: str
    winner_driver: str
    second_driver: str
    third_driver: str
    fourth_driver: str
    fifth_driver: str
    fastest_lap_driver: str
    first_retirement_driver: str
    safety_car: bool
    championship: Optional[dict] = None


class AdminFeedbackRequest(BaseModel):
    sender_name: str
    sender_contact: str
    message: str


# --- ЭНДПОИНТЫ ---

class LanguagePreference(BaseModel):
    language: Language


@web_app.get("/api/account/language")
async def account_language(response: Response, user_id: int | None = Depends(get_optional_voter_id)):
    response.headers["Cache-Control"] = "private, no-store"
    return {"language": await get_language(user_id) if user_id is not None else None}


@web_app.post("/api/account/language")
async def save_account_language(preference: LanguagePreference, user_id: int = Depends(get_prediction_user_id)):
    await set_language(user_id, preference.language)
    return preference


@web_app.get("/api/account/companion")
async def api_companion(user_id: int = Depends(get_prediction_user_id)):
    from app.services.companion import preferences
    preference = await preferences(user_id)
    if preference is None:
        raise HTTPException(404, "Account not found")
    preference["telegram_linked"] = bool(preference.pop("telegram_id"))
    return preference


@web_app.post("/api/account/companion")
async def api_save_companion(settings: CompanionRequest, user_id: int = Depends(get_prediction_user_id)):
    from app.services.companion import preferences, save
    preference = await preferences(user_id)
    if preference is None:
        raise HTTPException(404, "Account not found")
    if settings.channel == "telegram" and not preference["telegram_id"]:
        raise HTTPException(409, "Link your Telegram account first")
    await save(user_id, **settings.model_dump(exclude_unset=True))
    return {"status": "ok"}


@web_app.get("/api/settings")
async def api_get_settings(user_id: Optional[int] = Depends(get_optional_user_id)):
    """Получить текущие настройки пользователя. Для гостя возвращает дефолт."""
    if user_id is None:
        return {"timezone": "UTC", "notify_before": 60, "notify_before_minutes": [60], "notifications_enabled": False, "reminder_sessions": 31, "results_spoiler": False}
    return await get_user_settings(user_id)


@web_app.post("/api/settings")
async def api_save_settings(
        settings: SettingsRequest,
        user_id: int = Depends(get_current_user_id)
):
    """Сохранить настройки."""
    account_id = await get_or_create_user(user_id)
    return await api_save_account_settings(settings, account_id)


@web_app.get("/api/account/reminder-schedule")
async def api_reminder_schedule(user_id: int = Depends(get_prediction_user_id)):
    from app.services.session_alerts import SESSION_LABELS, upcoming_for_settings, upcoming_sessions
    from app.services.web_notifications import push_config

    now, schedule = await upcoming_for_settings()
    async with db.conn.execute("SELECT 1 FROM web_push_subscriptions WHERE user_id=? LIMIT 1", (user_id,)) as cursor:
        push_enabled = push_config()["enabled"] and await cursor.fetchone() is not None
    return {
        "push_enabled": push_enabled,
        "sessions": [{"event": event.get("event_name"), "kind": kind, "label": SESSION_LABELS[kind][0],
                      "english": SESSION_LABELS[kind][1], "start": start.isoformat()}
                     for event, kind, start in upcoming_sessions(schedule, now)],
    }


@web_app.get("/api/account/settings")
async def api_account_settings(user_id: int = Depends(get_prediction_user_id)):
    async with db.conn.execute("SELECT timezone,notify_before,notifications_enabled,reminder_sessions,results_spoiler,notify_before_mask,race_recap_enabled,notification_topics,notification_channel,(telegram_id IS NOT NULL) AS telegram_linked FROM users WHERE id=?", (user_id,)) as cursor:
        row = await cursor.fetchone()
    if row is None:
        raise HTTPException(404, "Account not found")
    from app.session_reminders import reminder_intervals
    result = dict(row)
    result["race_recap_enabled"] = bool(result["race_recap_enabled"])
    result["notify_before_minutes"] = reminder_intervals(result.pop("notify_before_mask"), result["notify_before"])
    return result


@web_app.post("/api/account/settings")
async def api_save_account_settings(settings: SettingsRequest, user_id: int = Depends(get_prediction_user_id)):
    from app.session_reminders import interval_mask
    minutes = settings.notify_before_minutes
    mask = interval_mask(minutes) if minutes is not None else None
    legacy = minutes[0] if minutes else settings.notify_before
    async with db.transaction() as conn:
        await conn.execute("UPDATE users SET timezone=?,notify_before=?,notify_before_mask=COALESCE(?,notify_before_mask),notifications_enabled=?,reminder_sessions=COALESCE(?,reminder_sessions),results_spoiler=COALESCE(?,results_spoiler),race_recap_enabled=COALESCE(?,race_recap_enabled),notification_topics=COALESCE(?,notification_topics),notification_channel=COALESCE(?,notification_channel),updated_at=CURRENT_TIMESTAMP WHERE id=?",
                              (settings.timezone,legacy,mask,int(settings.notifications_enabled),settings.reminder_sessions,
                               settings.results_spoiler,settings.race_recap_enabled,settings.notification_topics,settings.notification_channel,user_id))
    return {"status": "ok"}


def _serialize_prediction(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        field: bool(row[field]) if field == "safety_car" else row[field]
        for field in PREDICTION_FIELDS
    } | {
        "points": row.get("points"),
        "max_points": row.get("max_points"),
        "updated_at": row.get("updated_at"),
        "championship": row.get('championship') if 'championship' in row else json.loads(row.get('championship_json') or 'null'),
    }


@web_app.get('/api/predictions/championship')
async def api_prediction_championship():
    from app.services.championship import get_championship_context
    context = await get_prediction_context()
    if context.get('status') != 'ok' or not context.get('round'):
        return {'status': 'not_applicable', 'drivers': [], 'constructors': []}
    return await get_championship_context(context['season'], context['round'], phase='auto')


@web_app.get("/api/predictions/current")
async def api_prediction_current(user_id: int = Depends(get_prediction_user_id)):
    context = await get_prediction_context()
    profile = await get_prediction_profile(user_id)
    drivers = await get_prediction_drivers(int(context.get("season") or datetime.now(timezone.utc).year))
    prediction = None
    if context.get("round") is not None:
        prediction = await get_user_prediction(user_id, context["season"], context["round"])
    return {
        **context,
        "profile": profile,
        "drivers": drivers,
        "prediction": _serialize_prediction(prediction),
        "scoring_rules": PREDICTION_SCORING_RULES,
    }


@web_app.get("/api/predictions/preview")
async def api_prediction_preview():
    """Public event/rules only: never return accounts or saved predictions."""
    context = await get_prediction_context()
    return {
        **context,
        "drivers": await get_prediction_drivers(int(context.get("season") or datetime.now(timezone.utc).year)),
        "scoring_rules": PREDICTION_SCORING_RULES,
        "profile": {"display_name": "Гостевой черновик", "completed": True},
        "prediction": None,
    }


@web_app.get('/api/predictions/window')
async def api_prediction_window():
    """Public deadline/clock only; never include identities or saved selections."""
    return await get_prediction_context()


@web_app.post("/api/predictions/profile")
async def api_prediction_profile(
    data: PredictionProfileRequest,
    user_id: int = Depends(get_prediction_user_id),
):
    try:
        return await save_prediction_profile(user_id, data.display_name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@web_app.post("/api/predictions/current")
async def api_prediction_save(
    data: PredictionRequest,
    request: Request,
    user_id: int = Depends(get_prediction_user_id),
):
    # Дедлайн повторно вычисляется на сервере в момент записи, поэтому обход блокировки UI невозможен.
    context = await get_prediction_context()
    if context.get("status") != "ok":
        raise HTTPException(status_code=503, detail="Расписание этапа временно недоступно")
    if not context.get("is_open"):
        detail = ("Приём прогнозов закрыт: гонка уже началась" if context.get('race_day_exception')
                  else "Приём прогнозов закрыт: квалификация уже началась")
        raise HTTPException(status_code=409, detail=detail)
    drivers = await get_prediction_drivers(context["season"])
    allowed_codes = {item["code"] for item in drivers if item.get("code")}
    if not allowed_codes:
        raise HTTPException(503, "Список пилотов временно недоступен")
    title_context = None
    if data.championship is not None:
        from app.services.championship import get_championship_context
        title_context = await get_championship_context(context['season'], context['round'])
    try:
        prediction = await save_user_prediction(
            user_id,
            context["season"],
            context["round"],
            data.model_dump(),
            allowed_driver_codes=allowed_codes,
            require_sprint=bool(context.get("has_sprint")),
            championship_context=title_context,
            deadline_utc=context.get('deadline_utc'),
        )
    except ValueError as exc:
        from app.services.prediction_service import PredictionWindowClosed
        if isinstance(exc, PredictionWindowClosed):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Forward only a confirmed save, never a forecast's selections or an account ID.
    from app.services.posthog_bridge import confirmed_prediction
    await confirmed_prediction(db, request.cookies.get('turbotears_visitor', ''), user_id,
                               context['season'], context['round'])
    return {"status": "ok", "prediction": _serialize_prediction(prediction)}


@web_app.get("/api/predictions/leaderboard")
async def api_prediction_leaderboard(user_id: int = Depends(get_prediction_user_id),
                                    season: int | None = Query(None, ge=1950, le=2100)):
    return {**await get_prediction_leaderboard(season), "current_user_id": user_id}


@web_app.get("/api/predictions/mine/{season}/{round_num}")
async def api_personal_prediction_review(season: int, round_num: int, response: Response,
                                        user_id: int = Depends(get_prediction_user_id)):
    from app.services.prediction_service import get_personal_prediction_review
    response.headers["Cache-Control"] = "private, no-store"
    if not 1950 <= season <= 2100 or not 1 <= round_num <= 40:
        raise HTTPException(422, "Некорректный сезон или этап")
    review = await get_personal_prediction_review(user_id,season,round_num)
    if review is None:
        raise HTTPException(404, "У вас нет прогноза на этот этап")
    return review


@web_app.get("/api/predictions/personal-season")
async def api_prediction_personal_season(response: Response, user_id: int = Depends(get_prediction_user_id)):
    from app.services.prediction_social import personal_season
    response.headers["Cache-Control"] = "private, no-store"
    return await personal_season(user_id)


class LeagueCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=50)
    mode: Literal['season', 'cup'] = 'season'


class LeagueJoinRequest(BaseModel):
    token: str = Field(min_length=40, max_length=64)


class LeagueActionRequest(BaseModel):
    action: Literal["rotate", "leave"]


@web_app.get("/api/predictions/leagues")
async def api_prediction_leagues(response: Response, user_id: int = Depends(get_prediction_user_id)):
    from app.services.prediction_social import list_leagues
    response.headers["Cache-Control"] = "private, no-store"
    return {"leagues": await list_leagues(user_id)}


@web_app.post("/api/predictions/leagues")
async def api_prediction_league_create(data: LeagueCreateRequest, user_id: int = Depends(get_prediction_user_id)):
    from app.services.prediction_social import create_league
    try:
        return await create_league(user_id, data.name, data.mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@web_app.post("/api/predictions/leagues/join")
async def api_prediction_league_join(data: LeagueJoinRequest, user_id: int = Depends(get_prediction_user_id)):
    from app.services.prediction_social import join_league
    try:
        return await join_league(user_id, data.token)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@web_app.get("/api/predictions/leagues/{league_id}")
async def api_prediction_league_scores(league_id: int, response: Response,
                                      season: int | None = Query(None, ge=1950, le=2100),
                                      user_id: int = Depends(get_prediction_user_id)):
    from app.services.prediction_social import league_scores
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await league_scores(user_id, league_id, season)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


@web_app.post("/api/predictions/leagues/{league_id}")
async def api_prediction_league_manage(league_id: int, data: LeagueActionRequest, user_id: int = Depends(get_prediction_user_id)):
    from app.services.prediction_social import manage_league
    try:
        return await manage_league(user_id, league_id, data.action)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@web_app.post("/api/contact-admin")
async def api_contact_admin(
    data: AdminFeedbackRequest,
    user_id: Optional[int] = Depends(get_optional_user_id),
):
    try:
        feedback_id = await send_admin_feedback(
            sender_name=data.sender_name,
            sender_contact=data.sender_contact,
            message=data.message,
            telegram_id=user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"status": "sent", "id": feedback_id}


@web_app.get("/api/next-race", response_model=NextRaceResponse)
async def api_next_race(
        season: Optional[int] = None,
        user_id: Optional[int] = Depends(get_optional_user_id)
):
    """Информация о ближайшей гонке + таймер."""
    # Передаем user_id, чтобы дата гонки в шапке форматировалась как раньше
    data = await build_next_race_payload(season, user_id=user_id)

    if data.get("status") != "ok":
        return data

    try:
        current_season = data["season"]
        round_num = data["round"]

        # Загружаем расписание для таймера
        sessions = await asyncio.to_thread(get_weekend_schedule, current_season, round_num)

        if not sessions:
            return data

        now_utc = datetime.now(timezone.utc)
        sorted_sessions = []

        for s in sessions:
            dt = None
            if s.get("utc_iso"):
                try:
                    dt = datetime.fromisoformat(s["utc_iso"])
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                except:
                    pass

            if dt is None and isinstance(s.get("date"), datetime):
                dt = s["date"]
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)

            if dt:
                sorted_sessions.append({
                    "name": s.get("name", "Session"),
                    "dt": dt
                })

        sorted_sessions.sort(key=lambda x: x["dt"])

        next_session = None
        for s in sorted_sessions:
            if s["dt"] > now_utc:
                next_session = s
                break

        if next_session:
            name_map = {
                "Practice 1": "Практика 1",
                "Practice 2": "Практика 2",
                "Practice 3": "Практика 3",
                "Qualifying": "Квалификация",
                "Sprint": "Спринт",
                "Sprint Qualifying": "Спринт-квалификация",
                "Race": "Гонка",
            }
            ru_name = name_map.get(next_session["name"], next_session["name"])

            data["next_session_name"] = ru_name
            data["next_session_iso"] = next_session["dt"].strftime("%Y-%m-%dT%H:%M:%SZ")

    except Exception as e:
        print(f"ERROR calculating timer: {e}")

    return data


def _is_sprint_weekend_event(event: dict | None) -> bool:
    if not event:
        return False
    return bool(
        event.get("is_sprint_weekend")
        or event.get("sprint_start_utc")
        or event.get("sprint_quali_start_utc")
    )


@web_app.get("/api/season")
async def api_season(
        season: Optional[int] = Query(None),
        completed_only: bool = Query(False),
        session_type: str = Query("race"),
):
    if season is None:
        season = datetime.now().year
    races = await get_season_schedule_short_async(season)
    # Защита от "застывшего" async-кеша расписания (иногда обрезается до первых этапов).
    # Для текущего/будущего сезона при слишком коротком списке пробуем свежий sync-source.
    now_year = datetime.now().year
    if season >= now_year and races and len(races) < 8:
        try:
            fresh_races = await asyncio.to_thread(get_season_schedule_short, season)
            if fresh_races and len(fresh_races) > len(races):
                races = fresh_races
        except Exception:
            pass

    if completed_only and races:
        now_utc = datetime.now(timezone.utc)

        def _parse_session_dt(raw: Optional[str]) -> Optional[datetime]:
            if not raw:
                return None
            try:
                dt = datetime.fromisoformat(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt
            except Exception:
                return None

        def _is_passed(r: dict) -> bool:
            st = (session_type or "race").lower()
            sprint_session = st in {
                "sprint",
                "sprint_quali",
                "sprint-quali",
                "sprintquali",
            }
            if sprint_session and not _is_sprint_weekend_event(r):
                return False

            dt: Optional[datetime] = None
            if st == "quali":
                dt = _parse_session_dt(r.get("quali_start_utc"))
            elif st == "sprint":
                dt = _parse_session_dt(r.get("sprint_start_utc"))
            elif st in ("sprint_quali", "sprint-quali", "sprintquali"):
                dt = _parse_session_dt(r.get("sprint_quali_start_utc")) or _parse_session_dt(r.get("quali_start_utc"))
            elif st in ("practice", "practices", "fp"):
                dt = (
                    _parse_session_dt(r.get("practice1_start_utc"))
                    or _parse_session_dt(r.get("first_session_start_utc"))
                )
            else:
                dt = _parse_session_dt(r.get("race_start_utc"))

            if dt is not None:
                return dt <= now_utc

            # Fallback для старых/неполных расписаний
            date_str = r.get("date")
            if date_str:
                try:
                    return datetime.fromisoformat(date_str).date() <= now_utc.date()
                except Exception:
                    return False
            return False

        races = [r for r in races if _is_passed(r)]
    return {"season": season, "races": races}


# --- Голосования ---

class VoteRound(BaseModel):
    season: int = Field(ge=1950, le=2100)
    round: int = Field(ge=1, le=40)


class RaceVoteRequest(VoteRound):
    rating: int


class DriverVoteRequest(VoteRound):
    driver_code: str = Field(pattern=r"^[A-Z]{3}$")


class LeaderboardProfileRequest(BaseModel):
    display_name: Optional[str] = None
    participate: Optional[bool] = None
    prompt_seen: Optional[bool] = None


class GameAttempt(BaseModel):
    variant: str = Field(pattern=r"^(reaction|(timed|endless):(easy|medium|hard))$")


class ReactionScoreRequest(BaseModel):
    attempt: str = Field(min_length=32, max_length=32)
    time_ms: int = Field(strict=True, ge=80, le=60_000)


class RaceTelemetrySample(BaseModel):
    t: int = Field(ge=0, le=3_600_000)
    x: float = Field(ge=0, le=1536)
    y: float = Field(ge=0, le=1024)
    # Older game bundles used Phaser.Normalize (0..2pi). Accept both
    # representations and store the signed angle used by ghost playback.
    rotation: float = Field(ge=-3.142, le=6.284, allow_inf_nan=False)

    @field_validator("rotation")
    @classmethod
    def normalize_rotation(cls, value: float) -> float:
        return round(math.atan2(math.sin(value), math.cos(value)), 4)


class RaceGameScoreRequest(BaseModel):
    time_ms: int = Field(ge=15_000, le=3_600_000)
    track_id: str = "emerald-loop-v1"
    challenge_token: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{32}$')
    telemetry: list[RaceTelemetrySample] = Field(default_factory=list, max_length=6000)

    @field_validator("track_id")
    @classmethod
    def validate_track(cls, value: str) -> str:
        if value not in SUPPORTED_TRACK_IDS:
            raise ValueError("Unsupported track_id")
        return value

    @model_validator(mode="after")
    def validate_telemetry_timeline(self):
        if not self.telemetry:
            validate_race_path(self.track_id, [])
            return self
        if len(self.telemetry) < 2:
            raise ValueError("Telemetry must contain at least two samples")
        previous = -1
        for sample in self.telemetry:
            if sample.t <= previous:
                raise ValueError("Telemetry timestamps must be strictly increasing")
            previous = sample.t
        if self.telemetry[0].t != 0:
            raise ValueError("Telemetry must start at race time zero")
        if abs(self.telemetry[-1].t - self.time_ms) > 250:
            raise ValueError("Telemetry duration must match recorded race time")
        validate_race_path(self.track_id, [sample.model_dump() for sample in self.telemetry])
        return self


class ReflexGridScoreRequest(BaseModel):
    attempt: str = Field(min_length=32, max_length=32)
    mode: Literal["timed", "endless"]
    difficulty: Literal["easy", "medium", "hard"]
    score: int = Field(strict=True, ge=1, le=150)
    time_ms: int = Field(strict=True, ge=600, le=120_000)


@web_app.get("/api/votes/me")
async def api_votes_me(
    season: int = Query(...),
    user_id: Optional[int] = Depends(get_optional_voter_id),
):
    """Голоса общего аккаунта, включая веб-сессию без привязки Telegram."""
    if user_id is None:
        return {"race_votes": {}, "driver_votes": {}}
    race_votes, driver_votes = await get_votes_for_user_id(user_id, season)
    return {"race_votes": race_votes, "driver_votes": driver_votes}


# --- Общий профиль и лидерборды мини-игр ---

@web_app.get("/api/reaction-leaderboard/profile")
async def api_game_leaderboard_profile(
    user_id: int = Depends(get_current_user_id),
):
    """Общее имя и настройка участия для обеих мини-игр."""
    return await get_reaction_profile(user_id)


@web_app.post("/api/reaction-leaderboard/profile")
async def api_game_leaderboard_profile_save(
    body: LeaderboardProfileRequest,
    user_id: int = Depends(get_current_user_id),
):
    profile = await upsert_reaction_profile(
        user_id,
        display_name=body.display_name,
        participate=body.participate,
        prompt_seen=body.prompt_seen,
    )
    return {"profile": profile}


@web_app.get("/api/reaction-leaderboard")
async def api_reaction_leaderboard(
    user_id: Optional[int] = Depends(get_optional_user_id),
):
    return await get_reaction_leaderboard(user_id)


@web_app.post("/api/game-attempts")
async def api_start_attempt(body: GameAttempt, user_id: int = Depends(get_current_user_id)):
    return {"attempt": await start_game_attempt(user_id, body.variant)}


@web_app.post("/api/reaction-leaderboard/score")
async def api_reaction_leaderboard_score(
    body: ReactionScoreRequest,
    user_id: int = Depends(get_current_user_id),
):
    saved = await save_reaction_score(user_id, body.time_ms, body.attempt)
    return {"status": "ok", "saved": saved}


@web_app.get("/api/race-game-leaderboard")
async def api_race_game_leaderboard(
    response: Response,
    track_id: str = Query("emerald-loop-v1"),
    user_id: Optional[int] = Depends(get_optional_user_id),
):
    response.headers["Cache-Control"] = "no-store"
    if track_id not in SUPPORTED_TRACK_IDS:
        raise HTTPException(422, "Unsupported track_id")
    return await get_race_game_leaderboard(user_id, track_id=track_id)


@web_app.get("/api/race-game/ghost")
async def api_public_race_game_ghost(
    request: Request,
    track_id: str = Query("emerald-loop-v1"),
):
    """Public replay, independent of the viewer's account or session."""
    if track_id not in SUPPORTED_TRACK_IDS:
        raise HTTPException(422, "Unsupported track_id")
    data = {"track_id": track_id, "ghost": await get_race_game_ghost(track_id)}
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    tag = '"' + hashlib.sha256(body).hexdigest() + '"'
    headers = {"ETag": tag, "Cache-Control": "public, no-cache"}
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@web_app.post("/api/race-game-leaderboard/score")
async def api_race_game_leaderboard_score(
    body: RaceGameScoreRequest,
    user_id: int = Depends(get_current_user_id),
):
    profile = await get_reaction_profile(user_id)
    score_id = await save_race_game_score(
        user_id,
        body.time_ms,
        telemetry=[sample.model_dump() for sample in body.telemetry],
        track_id=body.track_id,
        return_score_id=True,
    )
    saved = bool(score_id)
    challenge_result = None
    if saved:
        from app.services import engagement
        account = await (await db.conn.execute('SELECT id FROM users WHERE telegram_id=?', (user_id,))).fetchone()
        if account:
            await engagement.activate_saved(account[0], 'race')
        if body.challenge_token:
            try:
                challenge_result = await engagement.record_challenge(body.challenge_token, user_id, score_id)
            except ValueError as exc:
                challenge_result = {'error': str(exc)}
            except Exception:
                engagement.logger.exception('Challenge association failed; race score remains saved')
                challenge_result = {'error': 'Заезд сохранён, но таблица вызова временно недоступна.'}
    leaderboard = (
        await get_race_game_leaderboard(user_id, track_id=body.track_id)
        if saved
        else None
    )
    reason = None if saved else (
        "leaderboard_opted_out" if not profile["participate"] else "invalid_score"
    )
    message = None if saved else (
        "Участие в общей таблице отключено. Включите его в настройках игрового профиля."
        if not profile["participate"]
        else "Результат не прошёл проверку и не был сохранён."
    )
    return {
        "status": "ok",
        "saved": saved,
        "leaderboard": leaderboard,
        "auto_enrolled": False,
        "reason": reason,
        "message": message,
        "challenge": challenge_result,
    }


@web_app.get("/api/reflex-grid-leaderboard")
async def api_reflex_grid_leaderboard(
    mode: str = Query(...),
    difficulty: str = Query(...),
    user_id: Optional[int] = Depends(get_optional_user_id),
):
    try:
        return await get_reflex_grid_leaderboard(mode, difficulty, user_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@web_app.post("/api/reflex-grid-leaderboard/score")
async def api_reflex_grid_leaderboard_score(
    body: ReflexGridScoreRequest,
    user_id: int = Depends(get_current_user_id),
):
    try:
        saved = await save_reflex_grid_score(
            user_id,
            body.mode,
            body.difficulty,
            body.score,
            body.time_ms,
            body.attempt,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"status": "ok", "saved": saved}


async def _validate_vote(body: VoteRound):
    from app.utils.voting_window import voting_closes_at
    schedule = await get_season_schedule_short_async(body.season)
    if not schedule:
        raise HTTPException(503, "Расписание временно недоступно")
    event = next((r for r in schedule if r.get("round") == body.round), None)
    if not event or event.get("is_cancelled") or event.get("is_testing"):
        raise HTTPException(422, "Этап не найден")
    now = datetime.now(timezone.utc)
    if isinstance(body, DriverVoteRequest):
        deadline = voting_closes_at(event)
        if deadline is None:
            raise HTTPException(503, "Не удалось проверить срок голосования")
        if now >= deadline:
            raise HTTPException(400, "Голосование за пилота дня закрыто")
    try:
        start = datetime.fromisoformat(event["race_start_utc"].replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise HTTPException(503, "Не удалось проверить время старта")
    if now < start + timedelta(hours=3):
        raise HTTPException(409, "Голосование ещё не открыто")
    results = await get_race_results_async(body.season, body.round)
    if results is None or results.empty or ("DataComplete" in results and not results["DataComplete"].all()):
        raise HTTPException(503, "Итоги гонки ещё не подтверждены")
    if isinstance(body, DriverVoteRequest):
        if "Abbreviation" not in results:
            raise HTTPException(503, "Состав гонки временно недоступен")
        if body.driver_code not in set(results["Abbreviation"]):
            raise HTTPException(422, "Пилот не участвовал в гонке")


@web_app.post("/api/votes/race")
async def api_votes_race(
    body: RaceVoteRequest,
    user_id: int = Depends(get_prediction_user_id),
):
    """Сохранить оценку гонки (1–5)."""
    if not 1 <= body.rating <= 5:
        raise HTTPException(400, "rating must be 1–5")
    await _validate_vote(body)
    await save_race_vote_for_user_id(user_id, body.season, body.round, body.rating)
    return {"status": "ok"}


@web_app.post("/api/votes/driver")
async def api_votes_driver(
    body: DriverVoteRequest,
    user_id: int = Depends(get_prediction_user_id),
):
    """Сохранить голос за пилота дня. Голосование закрывается через 3 дня после гонки."""
    await _validate_vote(body)
    await save_driver_vote_for_user_id(user_id, body.season, body.round, body.driver_code)
    return {"status": "ok"}


@web_app.get("/api/votes/stats")
async def api_votes_stats(season: int = Query(...)):
    """Средние оценки гонок для графика [(round, avg, count), ...]."""
    stats = await get_race_vote_stats(season)
    return {"stats": [{"round": r, "avg": a, "count": c} for r, a, c in stats]}


@web_app.get("/api/votes/driver-stats")
async def api_votes_driver_stats(season: int = Query(...)):
    """Сезонная статистика и победитель «Пилота дня» каждого этапа."""
    stats = await get_driver_vote_stats(season)
    round_winners = await get_driver_vote_round_winners(season)
    return {
        "stats": [{"driver_code": d, "count": c} for d, c in stats],
        "round_winners": [
            {"round": round_num, "driver_code": driver_code, "count": count}
            for round_num, driver_code, count in round_winners
        ],
    }


@web_app.get("/api/weekend-schedule", response_model=ScheduleResponse)
async def api_weekend_schedule(
        season: Optional[int] = Query(None),
        round_number: int = Query(..., description="Номер этапа"),
):
    # Убрали user_id. Возвращаем как было.
    if season is None:
        season = datetime.now().year

    raw_sessions = await asyncio.to_thread(get_weekend_schedule, season, round_number)

    name_map = {
        "Practice 1": "Практика 1",
        "Practice 2": "Практика 2",
        "Practice 3": "Практика 3",
        "Qualifying": "Квалификация",
        "Sprint": "Спринт",
        "Sprint Qualifying": "Спринт-квалификация",
        "Race": "Гонка",
    }

    for s in raw_sessions:
        raw_name = s.get("name", "Session")
        s["name"] = name_map.get(raw_name, raw_name)

    return {"sessions": raw_sessions}


@web_app.get("/api/drivers")
async def api_drivers(
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None),
        user_id: int | None = Depends(get_optional_voter_id),
):

    if season is None:
        season = datetime.now().year

    df = await get_driver_standings_async(season, round_number)

    if df.empty:
        return {"season": season, "round": round_number, "drivers": []}

    if "position" in df.columns:
        df["position"] = pd.to_numeric(df["position"], errors="coerce")
        df = sort_standings_zero_last(df)

    df = df.fillna("")

    favorite_drivers = set()
    if user_id:
        favorite_drivers, _ = await get_favorites_for_user_id(user_id)

    results = []
    for row in df.itertuples(index=False):
        driver_code = getattr(row, "driverCode", "")
        if not driver_code and getattr(row, "familyName", ""):
            driver_code = getattr(row, "familyName", "")[:3].upper()

        driver_id = getattr(row, "driverId", "") or (driver_code.lower() if driver_code else "")
        results.append({
            "position": getattr(row, "position", ""),
            "points": getattr(row, "points", 0),
            "code": driver_code,
            "name": f"{getattr(row, 'givenName', '')} {getattr(row, 'familyName', '')}",
            "is_favorite": driver_code in favorite_drivers,
            "number": getattr(row, "permanentNumber", "") or "",
            "constructorId": getattr(row, "constructorId", "") or "",
            "constructorName": getattr(row, "constructorName", "") or "",
            "driverId": driver_id,
        })

    return {"season": season, "round": df.attrs.get("round", round_number), "drivers": results}


@web_app.get('/api/championship-title')
async def api_championship_title(season: int, round_number: int, kind: str):
    if not 2025 <= season <= datetime.now().year or round_number < 1 or kind not in ('drivers', 'constructors'):
        raise HTTPException(status_code=400, detail='Некорректный сезон или зачёт')
    from app.services.standings_title import standings_title
    return await standings_title(season, round_number, kind)


@web_app.get("/api/driver-details")
async def api_driver_details(
    code: Optional[str] = Query(None, description="Driver code (e.g. ALO)"),
    driver_id: Optional[str] = Query(None, alias="driverId", description="Ergast driverId (e.g. alonso)"),
    season: Optional[int] = Query(None),
):
    """Карточка пилота: профиль, статистика сезона и карьеры, биография."""
    if season is None:
        season = datetime.now().year
    did = (driver_id or "").strip().lower()
    code_str = (code or "").strip().upper()
    if not did and not code_str:
        raise HTTPException(status_code=400, detail="Укажите code или driverId")

    # driverId из OpenF1 бывает числом (23, 44) — не Ergast driverId, нужен resolve через code
    if did.isdigit() and code_str:
        did = code_str.lower()

    # Если driverId выглядит как валидный Ergast ID (>3 символов, не число) — используем его напрямую
    # Если driverId короткий (3 символа = code) — resolve через get_driver_details_async
    details = await get_driver_details_async(did or code_str.lower(), season, code_str or None)

    # Фоллбэк: если не нашлось по driverId — пробуем по code
    if not details and code_str and did != code_str.lower():
        details = await get_driver_details_async(code_str.lower(), season, code_str)
    # Фоллбэк: если не нашлось по code — пробуем по оригинальному driverId (если отличается)
    if not details and driver_id and did != (driver_id or "").strip().lower():
        details = await get_driver_details_async((driver_id or "").strip().lower(), season, code_str or None)
    if not details:
        raise HTTPException(status_code=404, detail="Пилот не найден")
    return details


@web_app.get("/api/constructor-details")
async def api_constructor_details(
    constructorId: Optional[str] = Query(None, description="constructorId (e.g. ferrari)"),
    season: Optional[int] = Query(None),
):
    """Карточка команды: профиль, статистика сезона и карьеры, биография."""
    if season is None:
        season = datetime.now().year
    cid = (constructorId or "").strip().lower().replace(" ", "_")
    if not cid:
        raise HTTPException(status_code=400, detail="Укажите constructorId")
    details = await get_constructor_details_async(cid, season)
    if not details:
        raise HTTPException(status_code=404, detail="Команда не найдена")
    return details


@web_app.get("/api/constructors")
async def api_constructors(
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None),
        user_id: int | None = Depends(get_optional_voter_id),
):

    if season is None:
        season = datetime.now().year

    df = await get_constructor_standings_async(season, round_number)

    if df.empty:
        return {"season": season, "round": round_number, "constructors": []}

    if "position" in df.columns:
        df["position"] = pd.to_numeric(df["position"], errors="coerce")
        df = sort_standings_zero_last(df)

    df = df.fillna("")

    favorite_teams = set()
    if user_id:
        _, favorite_teams = await get_favorites_for_user_id(user_id)

    results = []
    for row in df.itertuples(index=False):
        team_name = getattr(row, "constructorName", "")
        results.append({
            "position": getattr(row, "position", ""),
            "points": getattr(row, "points", 0),
            "name": team_name,
            "constructorId": getattr(row, "constructorId", "") or "",
            "is_favorite": favorite_team_name(team_name) in favorite_teams
        })

    return {"season": season, "round": df.attrs.get("round", round_number), "constructors": results}


@web_app.get("/api/car-image")
async def api_car_image(
    team: str = Query(..., description="Название команды (Alpine, Ferrari и т.д.)"),
    season: Optional[int] = Query(None),
):
    """Возвращает изображение машины команды. Ищет в assets/{year}/cars/, fallback — assets/car/."""
    if season is None:
        season = datetime.now().year
    path = await asyncio.to_thread(get_car_image_path, team, season)
    if not path or not path.exists():
        raise HTTPException(status_code=404, detail="Изображение машины не найдено")
    suffix = path.suffix.lower()
    media_type = "image/avif" if suffix == ".avif" else "image/png" if suffix == ".png" else "image/jpeg"
    return FileResponse(path, media_type=media_type)


@web_app.get("/api/team-logo")
async def api_team_logo(
        team: str = Query(..., description="constructorId или название команды"),
        name: Optional[str] = Query(None, description="Полное название команды"),
        season: int = Query(None, description="Год сезона")
):
    """Возвращает логотип команды в формате PNG."""
    if season is None:
        season = datetime.now().year
    png_bytes = await asyncio.to_thread(_render_team_logo_png_bytes, team, name or team, season)
    if png_bytes is None:
        raise HTTPException(status_code=404, detail="Логотип не найден")
    return Response(content=png_bytes, media_type="image/png")


def _render_team_logo_png_bytes(team, name, season):
    img = _get_team_logo(team, name, season)
    if img is None:
        return None
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


PILOT_FALLBACK_PATH = PROJECT_ROOT / "app" / "assets" / "pilot" / "pilot.png"
PILOT_HEAD_CROP_RATIO = 0.35


def _normalize_key(text: str) -> str:
    s = (text or "").strip().lower()
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return "".join(ch for ch in s if ch.isalnum())


def _find_local_pilot_portrait_path(season: int, code: str | None, name: str | None) -> Path | None:
    # A verified identity-keyed set takes precedence over legacy, sometimes mislabeled files.
    identity = (code or "").upper()
    if identity and not (identity.isascii() and identity.isalpha() and len(identity) == 3):
        return None
    if not identity and name:
        identity = next((key for key, filename in DRIVER_CODE_TO_FILE.items()
                         if _normalize_key(Path(filename).stem) == _normalize_key(name)), "")
    if identity.isascii() and identity.isalpha() and len(identity) == 3:
        for suffix in (".webp", ".jpg"):
            verified = PROJECT_ROOT / "app" / "assets" / str(season) / "pilots" / f"{identity}{suffix}"
            if verified.is_file():
                return verified
    pilots_dir = PROJECT_ROOT / "app" / "assets" / str(season) / "pilots"
    if not pilots_dir.exists():
        return None

    candidates = []
    if name and not DRIVER_CODE_TO_FILE.get((code or "").upper()):
        candidates.append(name)
    if code:
        mapped = DRIVER_CODE_TO_FILE.get(code.upper(), "")
        if mapped:
            candidates.append(Path(mapped).stem)
        candidates.append(code)

    norm_candidates = {_normalize_key(c) for c in candidates if c}
    if not norm_candidates:
        return None

    for file_path in sorted(pilots_dir.iterdir()):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".avif"}:
            continue
        file_norm = _normalize_key(file_path.stem.strip())
        if file_norm in norm_candidates:
            return file_path
    return None


def _render_head_crop_png_bytes(path: Path) -> bytes:
    return render_head_crop_png_bytes(path, PILOT_HEAD_CROP_RATIO)


@web_app.get("/api/pilot-portrait")
async def api_pilot_portrait(
    request: Request,
    season: Optional[int] = Query(None),
    code: Optional[str] = Query(None),
    name: Optional[str] = Query(None),
    strict: bool = Query(False),
    compact: bool = Query(False),
):
    """Портрет пилота: local assets/{season}/pilots с кропом головы, fallback на дефолтный."""
    if season is None:
        season = datetime.now().year

    local_path = await asyncio.to_thread(_find_local_pilot_portrait_path, season, code, name)
    if local_path and local_path.exists():
        try:
            render = render_compact_portrait_webp if compact else _render_head_crop_png_bytes
            content = await asyncio.to_thread(render, local_path)
            tag = '"' + hashlib.sha256(content).hexdigest() + '"'
            cache = "public, max-age=86400" if compact else "public, max-age=0, must-revalidate"
            headers = {"ETag": tag, "Cache-Control": cache}
            candidates = request.headers.get("if-none-match", "").split(",")
            if any(value.strip().removeprefix("W/") in {tag, "*"} for value in candidates):
                return Response(status_code=304, headers=headers)
            return Response(content=content, media_type="image/webp" if compact else "image/png", headers=headers)
        except Exception:
            pass

    if compact:
        # Compact rows already have a driver-code fallback. No generic image or
        # cross-season lookup is needed for participants without local artwork.
        return Response(status_code=204, headers={"Cache-Control": "public, max-age=60"})
    if strict:
        raise HTTPException(status_code=404, detail="Verified portrait unavailable")
    if PILOT_FALLBACK_PATH.exists():
        return FileResponse(str(PILOT_FALLBACK_PATH), media_type="image/png")
    raise HTTPException(status_code=404, detail="Default portrait not found")


class HomeFavoritesRequest(BaseModel):
    drivers: List[str] = Field(max_length=2)
    teams: List[str] = Field(max_length=1)


@web_app.get("/api/favorites")
async def api_favorites(user_id: int = Depends(get_prediction_user_id)):
    drivers, teams = await get_favorites_for_user_id(user_id)
    async with db.conn.execute("SELECT drivers,teams FROM home_favorites WHERE user_id=?", (user_id,)) as cursor:
        row = await cursor.fetchone()
    # Removed favorites cannot remain on home, including removals made in the bot.
    def selected(kind, available, limit):
        saved = json.loads(row[kind]) if row else []
        if kind == "teams":
            saved = [favorite_team_name(name) for name in saved]
        ordered = [value for value in saved if value in available]
        return (ordered + [value for value in available if value not in ordered])[:limit]
    return {"drivers": drivers, "teams": teams,
            "home": {"drivers": selected("drivers", drivers, 2), "teams": selected("teams", teams, 1)}}


@web_app.post("/api/favorites/home")
async def save_home_favorites(item: HomeFavoritesRequest, user_id: int = Depends(get_prediction_user_id)):
    teams = [favorite_team_name(name) for name in item.teams]
    async with db.transaction() as conn:
        for values, table, column in ((item.drivers, 'favorite_drivers', 'driver_code'),
                                      (teams, 'favorite_teams', 'constructor_name')):
            async with conn.execute(f"SELECT {column} FROM {table} WHERE user_id=?", (user_id,)) as cursor:
                available = {row[0] for row in await cursor.fetchall()}
            if table == 'favorite_teams':
                available = {favorite_team_name(name) for name in available}
            if len(values) != len(set(values)) or not set(values) <= available:
                raise HTTPException(status_code=422, detail="Выберите разных участников из избранного")
            if len(values) != min(len(available), 2 if table == 'favorite_drivers' else 1):
                raise HTTPException(status_code=422, detail="Выберите двух пилотов и команду, если они есть в избранном")
        await conn.execute("INSERT INTO home_favorites(user_id,drivers,teams) VALUES(?,?,?) "
                           "ON CONFLICT(user_id) DO UPDATE SET drivers=excluded.drivers,teams=excluded.teams",
                           (user_id, json.dumps(item.drivers), json.dumps(teams)))
    return {"drivers": item.drivers, "teams": teams}


@web_app.post("/api/favorites/driver")
async def toggle_favorite_driver(
        item: FavoriteItem,
        user_id: int = Depends(get_prediction_user_id)
):
    async with db.transaction() as conn:
        cursor = await conn.execute('DELETE FROM favorite_drivers WHERE user_id=? AND driver_code=?', (user_id, item.id))
        status = 'removed' if cursor.rowcount else 'added'
        if not cursor.rowcount:
            await conn.execute('INSERT INTO favorite_drivers(user_id, driver_code) VALUES (?, ?)', (user_id, item.id))
    return {'status': status, 'id': item.id}


@web_app.post("/api/favorites/team")
async def toggle_favorite_team(
        item: FavoriteItem,
        user_id: int = Depends(get_prediction_user_id)
):
    return {'status': await toggle_saved_team(user_id, item.id), 'id': item.id}


def _get_latest_started_quali_round(schedule: list, now: datetime) -> Optional[int]:
    """Последний этап, квалификация которого уже началась согласно расписанию."""
    started_rounds: list[int] = []
    for event in schedule:
        qualifying_at = parse_utc_iso(event.get("quali_start_utc"))
        if qualifying_at is not None:
            if qualifying_at <= now:
                try:
                    started_rounds.append(int(event["round"]))
                except (KeyError, TypeError, ValueError):
                    continue
            continue

        # Старые записи расписания могут не содержать времени сессии.
        try:
            if datetime.fromisoformat(str(event.get("date") or "")).date() <= now.date():
                started_rounds.append(int(event["round"]))
        except (KeyError, TypeError, ValueError):
            continue

    return max(started_rounds) if started_rounds else None


def _empty_results_payload_during_active_weekend(schedule: list, now: datetime, season: int) -> dict:
    started_round = latest_started_weekend_round(schedule, now)
    race_info = next((r for r in schedule if r.get("round") == started_round), None) if started_round else None
    return {"results": [], "race_info": race_info, "season": season, "round": started_round}


def _build_race_results(df: pd.DataFrame, fav_drivers: set, fav_teams: set) -> tuple[list[dict], bool]:
    """
    Преобразует DataFrame результатов гонки в API-список.
    Возвращает (results, data_incomplete).
    """
    results: list[dict] = []
    data_incomplete = "DataComplete" in df.columns and not df["DataComplete"].fillna(False).all()

    if "Position" in df.columns:
        df = df.sort_values("Position")
    winner_elapsed = None
    if "Time" in df.columns and "Position" in df.columns:
        winner_rows = df[pd.to_numeric(df["Position"], errors="coerce").eq(1)]
        if not winner_rows.empty:
            winner_value = winner_rows.iloc[0].get("Time")
            if winner_value is not None and not pd.isna(winner_value):
                try:
                    candidate = pd.to_timedelta(winner_value).total_seconds()
                    if candidate >= 3600:
                        winner_elapsed = candidate
                except (TypeError, ValueError):
                    pass

    for row in df.itertuples(index=False):
        try:
            pos = int(getattr(row, "Position", 0))
            code = getattr(row, "Abbreviation", "") or getattr(row, "DriverNumber", "")
            given = getattr(row, "FirstName", "")
            family = getattr(row, "LastName", "")
            full_name = f"{given} {family}".strip() or code
            team = getattr(row, "TeamName", "")
            if not hasattr(row, "Points"):
                data_incomplete = True
            points = float(getattr(row, "Points", 0))
            if not math.isfinite(points):
                data_incomplete = True
                points = 0

            raw_time = getattr(row, "Time", None)
            time_text = None
            if raw_time is not None and not pd.isna(raw_time):
                if isinstance(raw_time, (pd.Timedelta, timedelta)):
                    total_seconds = raw_time.total_seconds()
                    if total_seconds > 0:
                        if pos > 1 and winner_elapsed is not None and total_seconds >= 3600:
                            delta = total_seconds - winner_elapsed
                            time_text = f"+{delta:.3f} с" if delta >= 0 else None
                        elif pos > 1 and total_seconds < 3600:
                            time_text = f"+{total_seconds:.3f} с"
                        else:
                            hours = int(total_seconds // 3600)
                            minutes = int(total_seconds // 60) % 60
                            seconds = total_seconds % 60
                            time_text = f"{hours}:{minutes:02d}:{seconds:06.3f}" if hours else f"{minutes}:{seconds:06.3f}"
                else:
                    time_text = str(raw_time).strip() or None
            raw_status = getattr(row, "Status", None)
            status = str(raw_status).strip() if raw_status is not None and not pd.isna(raw_status) else None

            if code == "?" or (full_name and "?" in str(full_name)):
                data_incomplete = True
            if full_name and full_name.strip() == "":
                data_incomplete = True

            results.append({
                "position": pos,
                "code": code,
                "name": full_name,
                "team": team,
                "points": points,
                "time": time_text if pos == 1 else None,
                "gap": time_text if pos > 1 else None,
                "status": status,
                "grid_position": _optional_grid_position(getattr(row, "GridPosition", None)),
                "is_favorite_driver": code in fav_drivers,
                "is_favorite_team": isinstance(team, str) and favorite_team_name(team) in fav_teams
            })
        except Exception:
            continue

    if len(results) >= 10 and all(row["points"] == 0 for row in results if 1 <= row["position"] <= 10):
        data_incomplete = True
    return results, data_incomplete


def _optional_grid_position(value):
    try:
        number = float(value)
        return int(number) if math.isfinite(number) and number.is_integer() and number > 0 else None
    except (TypeError, ValueError):
        return None


@web_app.get("/api/race-impact")
async def api_race_impact(season: int = Query(ge=1950, le=2100), round_num: int = Query(ge=1, le=40)):
    """Standings movement is based on official before/after tables, not guesses."""
    if round_num == 1:
        return {"changes": [], "note": "Первый этап сезона — предыдущего зачёта нет."}
    before, after = await asyncio.gather(get_driver_standings_async(season, round_num - 1), get_driver_standings_async(season, round_num))
    if before is None or after is None or before.empty or after.empty:
        return {"changes": [], "note": "Изменения чемпионата пока не подтверждены."}
    def positions(frame):
        result = {}
        for _, row in frame.iterrows():
            try:
                position = int(row["position"])
                if position > 0:
                    result[str(row["driverCode"])] = position
            except (KeyError, TypeError, ValueError):
                continue
        return result
    old, new = positions(before), positions(after)
    return {"changes": [{"code": code, "position": pos, "change": old[code] - pos} for code, pos in sorted(new.items(), key=lambda item: item[1]) if code in old and old[code] != pos][:5],
            "note": "Изменение зачёта за весь уик-энд, включая спринт и корректировки."}


@web_app.get("/api/race-results")
async def api_race_results(
        user_id: Optional[int] = Depends(get_optional_user_id),
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None, alias="round"),
):
    if season is None:
        season = datetime.now().year

    schedule = await get_season_schedule_short_async(season)
    if not schedule:
        return {"results": [], "race_info": None, "season": season, "round": round_number}
    try:
        schedule = sorted(schedule, key=lambda r: int(r.get("round") or 10 ** 9))
    except Exception:
        pass

    now = datetime.now(timezone.utc)
    completed_rounds: list[int] = []
    if round_number is not None:
        round_num = round_number
        race_info = next((r for r in schedule if r.get("round") == round_num), None)
        df = await get_race_results_async(season, round_num)
    else:
        for r in schedule:
            if not r.get("race_start_utc"):
                continue
            try:
                race_dt = datetime.fromisoformat(r["race_start_utc"])
                if race_dt.tzinfo is None:
                    race_dt = race_dt.replace(tzinfo=timezone.utc)
                finish_offset = 9 if r.get("is_testing") else 1
                if now > race_dt + timedelta(hours=finish_offset):
                    completed_rounds.append(int(r["round"]))
                else:
                    break
            except Exception:
                continue

        if not completed_rounds:
            return {"results": [], "race_info": None, "season": season, "round": None}

        latest_completed_round = completed_rounds[-1]
        # "Latest" means the newest available classification, even during a new weekend.
        round_num = latest_completed_round
        race_info = next((r for r in schedule if r.get("round") == round_num), None)
        df = await get_race_results_async(season, round_num)

        if df is None or df.empty:
            # UX fallback: если у последнего завершенного этапа пусто, ищем ближайший предыдущий с данными.
            for rn in reversed(completed_rounds[:-1]):
                candidate_df = await get_race_results_async(season, rn)
                if candidate_df is not None and not candidate_df.empty:
                    round_num = rn
                    race_info = next((r for r in schedule if r.get("round") == rn), None)
                    df = candidate_df
                    break

    if df is None or df.empty:
        return {"results": [], "race_info": race_info, "season": season, "round": round_num}

    fav_drivers = set()
    fav_teams = set()
    if user_id:
        fav_drivers = set(await get_favorite_drivers(user_id))
        fav_teams = set(await get_favorite_teams(user_id))

    results, data_incomplete = _build_race_results(df, fav_drivers, fav_teams)

    if data_incomplete:
        # Для latest-режима пробуем предыдущие завершенные этапы, если текущий пришел "грязным".
        if round_number is None and completed_rounds:
            try:
                current_round = int(round_num)
            except Exception:
                current_round = None
            prev_rounds = [rn for rn in completed_rounds if current_round is None or rn < current_round]
            for rn in reversed(prev_rounds):
                candidate_df = await get_race_results_async(season, rn)
                if candidate_df is None or candidate_df.empty:
                    continue
                candidate_results, candidate_incomplete = _build_race_results(candidate_df, fav_drivers, fav_teams)
                if candidate_results and not candidate_incomplete:
                    return {
                        "season": season,
                        "round": rn,
                        "race_info": next((r for r in schedule if r.get("round") == rn), None),
                        "results": candidate_results,
                        "data_incomplete": False,
                    }
        return {
            "results": [],
            "race_info": race_info,
            "season": season,
            "round": round_num,
            "data_incomplete": True,
        }

    return {
        "season": season,
        "round": round_num,
        "race_info": race_info,
        "results": results,
        "data_incomplete": False,
    }


@web_app.get("/api/sprint-results")
async def api_sprint_results(
        user_id: Optional[int] = Depends(get_optional_user_id),
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None, alias="round"),
):
    if season is None:
        season = datetime.now().year
    schedule = await get_season_schedule_short_async(season)
    if not schedule:
        return {"results": [], "race_info": None, "season": season, "round": None}

    now_utc = datetime.now(timezone.utc)
    if round_number is not None:
        round_num = round_number
        race_info = next((r for r in schedule if r.get("round") == round_num), None)
        if not _is_sprint_weekend_event(race_info):
            return {"results": [], "race_info": race_info, "season": season, "round": round_num}
        df = await get_sprint_results_async(season, round_num)
        if df is None or df.empty:
            return {"results": [], "race_info": race_info, "season": season, "round": round_num}
    else:
        passed_rounds = []
        for r in schedule:
            if not _is_sprint_weekend_event(r):
                continue
            try:
                if r.get("sprint_start_utc"):
                    sprint_dt = datetime.fromisoformat(r["sprint_start_utc"])
                    if sprint_dt.tzinfo is None:
                        sprint_dt = sprint_dt.replace(tzinfo=timezone.utc)
                    if sprint_dt <= now_utc:
                        passed_rounds.append(r["round"])
                    continue
                # Фоллбэк для старых расписаний без sprint_start_utc
                if r.get("date") and datetime.fromisoformat(r["date"]).date() <= now_utc.date():
                    passed_rounds.append(r["round"])
            except Exception:
                continue

        if not passed_rounds:
            return {"results": [], "race_info": None, "season": season, "round": None}

        round_num = None
        df = pd.DataFrame()
        for rn in reversed(passed_rounds):
            sprint_df = await get_sprint_results_async(season, rn)
            if sprint_df is not None and not sprint_df.empty:
                round_num = rn
                df = sprint_df
                break

        if round_num is None or df.empty:
            return {"results": [], "race_info": None, "season": season, "round": None}


        race_info = next((r for r in schedule if r.get("round") == round_num), None)

    fav_drivers = set()
    fav_teams = set()
    if user_id:
        fav_drivers = set(await get_favorite_drivers(user_id))
        fav_teams = set(await get_favorite_teams(user_id))

    results = []
    if "Position" in df.columns:
        df = df.sort_values("Position")

    def _duration_text(value) -> str:
        if value is None:
            return "—"
        try:
            if pd.isna(value):
                return "—"
        except (TypeError, ValueError):
            pass
        if isinstance(value, (pd.Timedelta, timedelta)):
            total = value.total_seconds()
            if total < 0:
                return "—"
            hours = int(total // 3600)
            minutes = int((total % 3600) // 60)
            seconds = total % 60
            return f"{hours}:{minutes:02d}:{seconds:06.3f}" if hours else f"{minutes}:{seconds:06.3f}"
        text = str(value).replace("0 days ", "").strip()
        return text if text and text.lower() not in {"nan", "nat"} else "—"

    def _gap_text(value, position: int) -> str:
        if position == 1:
            return "—"
        try:
            if isinstance(value, (pd.Timedelta, timedelta)):
                return f"+{value.total_seconds():.3f}"
        except (TypeError, ValueError):
            return "—"
        text = _duration_text(value)
        if text == "—":
            return text
        if text.startswith("0:"):
            text = text[2:]
        return text if text.startswith("+") else f"+{text}"

    for row in df.itertuples(index=False):
        try:
            pos = int(getattr(row, "Position", 0))
            code = getattr(row, "Abbreviation", "") or getattr(row, "DriverNumber", "")
            given = getattr(row, "FirstName", "")
            family = getattr(row, "LastName", "")
            full_name = f"{given} {family}".strip() or code
            team = getattr(row, "TeamName", "")
            points = float(getattr(row, "Points", 0))
            raw_time = getattr(row, "Time", None)
            time_text = _duration_text(raw_time)
            status = str(getattr(row, "Status", "") or "").strip() or "Классифицирован"
            if points == 0:
                points = points_for_race_position(pos)
            results.append({
                "position": pos,
                "code": code,
                "name": full_name,
                "team": team,
                "points": points,
                "time": time_text,
                "gap": _gap_text(raw_time, pos),
                "status": status,
                "is_favorite_driver": code in fav_drivers,
                "is_favorite_team": isinstance(team, str) and favorite_team_name(team) in fav_teams
            })
        except Exception:
            continue

    return {
        "season": season,
        "round": round_num,
        "race_info": race_info,
        "results": results,
    }


def _segment_by_position(pos: int) -> str:
    if pos <= 10:
        return "Q3"
    if pos <= 16:
        return "Q2"
    return "Q1"


def _build_quali_payload(
    season: int,
    round_num: int | None,
    schedule: list[dict],
    raw_results: list[dict],
) -> dict:
    race_info = next(
        (race for race in schedule if race.get("round") == round_num),
        None,
    )
    results = []
    for row in raw_results:
        position = int(row.get("position") or 0)
        results.append({
            "position": position,
            "driver": row.get("driver", "?"),
            "name": row.get("name", ""),
            "best": row.get("best", "-"),
            "segment": _segment_by_position(position),
        })
    return {
        "season": season,
        "round": round_num,
        "race_info": race_info,
        "results": results,
    }


def _available_practice_sessions(event: dict | None) -> list[int]:
    if not event:
        return []
    configured = event.get("available_practice_sessions")
    if isinstance(configured, list):
        available = sorted({
            int(value)
            for value in configured
            if str(value).isdigit() and int(value) in {1, 2, 3}
        })
        if available:
            return available
    if _is_sprint_weekend_event(event):
        return [1]
    return [1, 2, 3]


def _session_has_started(event: dict, session_number: int, now_utc: datetime) -> bool:
    raw_start = event.get(f"practice{session_number}_start_utc")
    if raw_start:
        try:
            started_at = datetime.fromisoformat(raw_start)
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=timezone.utc)
            return started_at <= now_utc
        except (TypeError, ValueError):
            return False
    try:
        return datetime.fromisoformat(str(event.get("date") or "")).date() <= now_utc.date()
    except ValueError:
        return False


@web_app.get("/api/practice-results")
async def api_practice_results(
    user_id: Optional[int] = Depends(get_optional_user_id),
    season: Optional[int] = Query(None),
    round_number: Optional[int] = Query(None, alias="round"),
    session_number: int = Query(1, alias="session", ge=1, le=3),
):
    if season is None:
        season = datetime.now().year
    schedule = await get_season_schedule_short_async(season)
    now_utc = datetime.now(timezone.utc)

    event = None
    latest_candidates: list[dict] = []
    is_latest_request = round_number is None
    if round_number is not None:
        event = next((race for race in (schedule or []) if race.get("round") == round_number), None)
    else:
        latest_candidates = [
            race
            for race in (schedule or [])
            if 1 in _available_practice_sessions(race)
            and _session_has_started(race, 1, now_utc)
        ]
        if latest_candidates:
            event = max(latest_candidates, key=lambda race: int(race.get("round") or 0))
            round_number = int(event["round"])

    requested_round = round_number
    data_fallback = False

    if not event or round_number is None:
        return {
            "season": season,
            "round": round_number,
            "requested_round": requested_round,
            "session": session_number,
            "available_sessions": [],
            "is_sprint_weekend": False,
            "data_fallback": False,
            "race_info": event,
            "results": [],
        }

    available_sessions = _available_practice_sessions(event)
    if (
        session_number not in available_sessions
        or not _session_has_started(event, session_number, now_utc)
    ):
        results = []
    else:
        results = await get_practice_results_async(
            season,
            round_number,
            session_number,
            limit=100,
        )
    if is_latest_request and not results:
        previous_events = sorted(
            latest_candidates,
            key=lambda race: int(race.get("round") or 0),
            reverse=True,
        )
        for fallback_event in previous_events:
            fallback_round = int(fallback_event.get("round") or 0)
            if fallback_round <= 0 or fallback_round >= round_number:
                continue
            fallback_sessions = _available_practice_sessions(fallback_event)
            if (
                session_number not in fallback_sessions
                or not _session_has_started(fallback_event, session_number, now_utc)
            ):
                continue
            fallback_results = await get_practice_results_async(
                season,
                fallback_round,
                session_number,
                limit=100,
            )
            if fallback_results:
                event = fallback_event
                round_number = fallback_round
                available_sessions = fallback_sessions
                results = fallback_results
                data_fallback = True
                break

    favorite_drivers: set[str] = set()
    if user_id:
        favorite_drivers = {
            str(code).upper()
            for code in await get_favorite_drivers(user_id)
        }

    return {
        "season": season,
        "round": round_number,
        "requested_round": requested_round,
        "session": session_number,
        "available_sessions": available_sessions,
        "is_sprint_weekend": _is_sprint_weekend_event(event),
        "data_fallback": data_fallback,
        "race_info": event,
        "results": [
            {
                **row,
                "is_favorite_driver": str(row.get("driver") or "").upper() in favorite_drivers,
            }
            for row in results
        ],
    }


@web_app.get("/api/quali-results")
async def api_quali_results(
        user_id: Optional[int] = Depends(get_optional_user_id),
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None, alias="round"),
):
    def _has_meaningful_quali_data(rows: list[dict]) -> bool:
        if not rows:
            return False
        good_rows = 0
        for row in rows:
            name = str(row.get("name") or "").strip()
            driver = str(row.get("driver") or "").strip()
            best = str(row.get("best") or "").strip()
            has_identity = name not in {"", "?"} or driver not in {"", "?"}
            has_time = best not in {"", "-", "—"}
            if has_identity and has_time:
                good_rows += 1
        min_good = min(5, len(rows))
        return good_rows >= max(2, min_good)

    if season is None:
        season = datetime.now().year
    now_utc = datetime.now(timezone.utc)
    schedule = await get_season_schedule_short_async(season)
    if round_number is not None:
        round_num = round_number
        try:
            round_num, q_results = await get_quali_for_round_async(season, round_number, limit=100)
        except Exception:
            q_results = []
        base_payload = _build_quali_payload(season, round_num, schedule or [], q_results)
    else:
        cached = await get_cached_quali_results(season)
        scheduled_round = _get_latest_started_quali_round(schedule or [], now_utc)
        exact_results: list[dict] = []
        if scheduled_round is not None:
            try:
                _, exact_results = await get_quali_for_round_async(
                    season,
                    scheduled_round,
                    limit=100,
                )
            except Exception:
                exact_results = []

        if exact_results:
            # Latest uses exactly the same provider and parser as Archive.
            base_payload = _build_quali_payload(
                season,
                scheduled_round,
                schedule or [],
                exact_results,
            )
            if _has_meaningful_quali_data(base_payload["results"]):
                await set_cached_quali_results(season, base_payload)
        else:
            # Fallback for incomplete schedules and historical seasons.
            data = await _get_latest_quali_async(season, limit=100)
            if data:
                detected_round, detected_results = data
                fresh_payload = _build_quali_payload(
                    season,
                    detected_round,
                    schedule or [],
                    detected_results,
                )
                detected_is_current = (
                    scheduled_round is None
                    or detected_round is not None
                    and int(detected_round) >= int(scheduled_round)
                )
                if detected_is_current:
                    base_payload = fresh_payload
                    if _has_meaningful_quali_data(base_payload["results"]):
                        await set_cached_quali_results(season, base_payload)
                elif cached and int(cached.get("round") or 0) >= int(scheduled_round):
                    base_payload = cached
                else:
                    base_payload = _build_quali_payload(
                        season,
                        scheduled_round,
                        schedule or [],
                        [],
                    )
            elif cached and (
                scheduled_round is None
                or int(cached.get("round") or 0) >= int(scheduled_round)
            ):
                base_payload = cached
            else:
                base_payload = _build_quali_payload(
                    season,
                    scheduled_round,
                    schedule or [],
                    [],
                )

    # Персональная отметка избранных пилотов: только в ответе, не в кэше.
    if not user_id:
        return base_payload

    fav_drivers = {str(code).upper() for code in (await get_favorite_drivers(user_id))}
    if not fav_drivers:
        return base_payload

    results_with_favs = []
    for row in base_payload.get("results", []):
        driver_code = str(row.get("driver", "")).upper()
        results_with_favs.append({
            **row,
            "is_favorite_driver": driver_code in fav_drivers,
        })

    return {
        **base_payload,
        "results": results_with_favs,
    }


@web_app.get("/api/sprint-quali-results")
async def api_sprint_quali_results(
        user_id: Optional[int] = Depends(get_optional_user_id),
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None, alias="round"),
):
    if season is None:
        season = datetime.now().year
    schedule = await get_season_schedule_short_async(season)
    if not schedule:
        return {"results": [], "race_info": None, "season": season, "round": None}

    now_utc = datetime.now(timezone.utc)
    if round_number is not None:
        round_num = round_number
        race_info = next((r for r in schedule if r.get("round") == round_num), None)
        if not _is_sprint_weekend_event(race_info):
            return {"results": [], "race_info": race_info, "season": season, "round": round_num}
        sq_results = await get_sprint_quali_results_async(season, round_num, limit=100)
        if not sq_results:
            return {"results": [], "race_info": race_info, "season": season, "round": round_num}
    else:
        passed_rounds = []
        for r in schedule:
            if not _is_sprint_weekend_event(r):
                continue
            try:
                sq_dt = None
                if r.get("sprint_quali_start_utc"):
                    sq_dt = datetime.fromisoformat(r["sprint_quali_start_utc"])
                elif r.get("quali_start_utc"):
                    sq_dt = datetime.fromisoformat(r["quali_start_utc"])
                if sq_dt is not None:
                    if sq_dt.tzinfo is None:
                        sq_dt = sq_dt.replace(tzinfo=timezone.utc)
                    if sq_dt <= now_utc:
                        passed_rounds.append(r["round"])
                    continue
                # Фоллбэк для старых расписаний без sprint_quali_start_utc
                if r.get("date") and datetime.fromisoformat(r["date"]).date() <= now_utc.date():
                    passed_rounds.append(r["round"])
            except Exception:
                continue

        if not passed_rounds:
            return {"results": [], "race_info": None, "season": season, "round": None}

        round_num = None
        sq_results = []
        for rn in reversed(passed_rounds):
            data = await get_sprint_quali_results_async(season, rn, limit=100)
            if data:
                round_num = rn
                sq_results = data
                break

        if round_num is None or not sq_results:
            return {"results": [], "race_info": None, "season": season, "round": None}

        race_info = next((r for r in schedule if r.get("round") == round_num), None)
    fav_drivers = set()
    if user_id:
        fav_drivers = {str(code).upper() for code in (await get_favorite_drivers(user_id))}
    results = []
    for r in sq_results:
        pos = r.get("position", 0)
        driver_code = r.get("driver", "")
        results.append({
            "position": pos,
            "driver": driver_code,
            "name": r.get("name", ""),
            "best": r.get("best", "-"),
            "segment": _segment_by_position(pos),
            "is_favorite_driver": str(driver_code).upper() in fav_drivers,
        })

    return {
        "season": season,
        "round": round_num,
        "race_info": race_info,
        "results": results,
    }


@web_app.get("/api/race-details")
async def api_race_details(
        season: int = Query(..., description="Год сезона"),
        round_number: int = Query(..., description="Номер этапа", alias="round")
):
    """Возвращает полную инфу о трассе и расписание уикенда"""
    data = await get_event_details_async(season, round_number)

    if not data:
        # Fallback: если FastF1 не отдал event details, пробуем собрать минимум из сезонного расписания.
        schedule = await get_season_schedule_short_async(season)
        race = next((r for r in (schedule or []) if int(r.get("round", 0)) == int(round_number)), None)
        if not race:
            raise HTTPException(status_code=404, detail="Race not found")
        data = {
            "round": round_number,
            "event_name": race.get("event_name") or f"Round {round_number}",
            "official_name": race.get("event_name") or "",
            "country": race.get("country") or "",
            "location": race.get("location") or "",
            "event_format": "",
            "sessions": get_weekend_schedule(season, round_number) or [],
        }

    # Русификация сессий для API
    name_map = {
        "Practice 1": "Практика 1",
        "Practice 2": "Практика 2",
        "Practice 3": "Практика 3",
        "Qualifying": "Квалификация",
        "Sprint": "Спринт",
        "Sprint Qualifying": "Спринт-квалификация",
        "Race": "Гонка",
    }

    if "sessions" in data:
        for s in data["sessions"]:
            raw = s.get("name", "")
            s["name"] = name_map.get(raw, raw)

    return data




def _get_last_completed_race_round_for_standings(schedule: list) -> int | None:
    """Номер последнего завершённого этапа (для standings)."""
    ev = last_completed_race(schedule, datetime.now(timezone.utc))
    return ev["round"] if ev else None


def _get_passed_races(schedule: list, now: datetime) -> list:
    """Этапы, гонки которых уже завершились (логика как в last_completed_race)."""
    passed = []
    for r in schedule:
        if not r.get("race_start_utc"):
            # Fallback для расписаний без race_start_utc (например, в тестовых моках):
            # считаем этап прошедшим, если его дата <= текущей UTC-даты.
            try:
                date_str = r.get("date")
                if date_str and datetime.fromisoformat(date_str).date() <= now.date():
                    passed.append(r)
                else:
                    break
            except Exception:
                continue
            continue
        try:
            race_dt = datetime.fromisoformat(r["race_start_utc"])
            if race_dt.tzinfo is None:
                race_dt = race_dt.replace(tzinfo=timezone.utc)
            finish_offset = 9 if r.get("is_testing") else 1
            if now > race_dt + timedelta(hours=finish_offset):
                passed.append(r)
            else:
                break
        except Exception:
            continue
    return passed


async def _build_driver_comparison(driver_codes: list[str], season: int):
    """Load one season once and build comparable series for any number of drivers."""
    schedule = await get_season_schedule_short_async(season)
    if not schedule:
        return {"error": f"Нет расписания на {season} год"}

    now = datetime.now(timezone.utc)
    passed_races = _get_passed_races(schedule, now)
    preloaded_race_results: dict[int, pd.DataFrame] = {}

    # Если гонка уже стартовала, но еще не прошёл буфер +1ч, и результаты уже доступны,
    # включаем этап в сравнение сразу.
    latest_started_race = None
    for r in schedule:
        race_start_utc = r.get("race_start_utc")
        if not race_start_utc:
            continue
        try:
            race_dt = datetime.fromisoformat(race_start_utc)
            if race_dt.tzinfo is None:
                race_dt = race_dt.replace(tzinfo=timezone.utc)
            if race_dt <= now:
                latest_started_race = r
            else:
                break
        except Exception:
            continue

    if latest_started_race is not None:
        passed_rounds = {int(r.get("round", 0)) for r in passed_races}
        latest_round = int(latest_started_race.get("round") or 0)
        if latest_round > 0 and latest_round not in passed_rounds:
            latest_df = await get_race_results_async(season, latest_round)
            if latest_df is not None and not latest_df.empty:
                passed_races.append(latest_started_race)
                preloaded_race_results[latest_round] = latest_df

    if not passed_races:
        return {"error": f"В {season} году еще не было прошедших гонок для сравнения."}

    labels: list[str] = []
    quali_tasks = []
    rounds: list[int] = []
    missing_race_rounds: list[int] = []
    race_tasks = []

    for race in passed_races:
        round_num = race["round"]
        rounds.append(round_num)
        labels.append(race.get("event_name", f"Этап {round_num}").replace(" Grand Prix", "").replace("Gp", ""))
        if round_num not in preloaded_race_results:
            missing_race_rounds.append(round_num)
            race_tasks.append(get_race_results_async(season, round_num))
        quali_tasks.append(get_quali_for_round_async(season, round_num, limit=100))

    loaded_race_results = await asyncio.gather(*race_tasks, return_exceptions=True)
    race_by_round: dict[int, pd.DataFrame | Exception] = dict(preloaded_race_results)
    for rn, loaded in zip(missing_race_rounds, loaded_race_results):
        race_by_round[rn] = loaded
    race_results = [race_by_round.get(rn, pd.DataFrame()) for rn in rounds]
    if any(not isinstance(frame, pd.DataFrame) or frame.empty for frame in race_results):
        return {"error": "Часть протоколов гонок недоступна. Неполную выборку нельзя считать нулевыми результатами."}
    quali_results = await asyncio.gather(*quali_tasks, return_exceptions=True)

    # Championship totals must use the same source as /api/drivers: race-only
    # sums omit sprints and can miss retrospective championship adjustments.
    standings = await get_driver_standings_async(season, None)
    if standings is None or standings.empty:
        return {"error": "Официальный зачёт недоступен. Попробуйте обновить сравнение позже."}
    championship_points = {
        str(row.get("driverCode", "")).upper(): float(row["points"])
        for _, row in standings.iterrows()
        if pd.notna(row.get("points"))
    }
    if any(code not in championship_points for code in driver_codes):
        return {"error": "Не для всех выбранных пилотов доступны очки официального зачёта."}

    histories: dict[str, list[float]] = {code: [] for code in driver_codes}
    race_wins: dict[str, int] = {code: 0 for code in driver_codes}
    quali_wins: dict[str, int] = {code: 0 for code in driver_codes}
    quali_samples = 0

    for df, quali_payload in zip(race_results, quali_results):
        round_points: dict[str, float] = {code: 0.0 for code in driver_codes}
        grid_positions: dict[str, int] = {}

        if df is not None and not isinstance(df, Exception) and not df.empty:
            if "Abbreviation" in df.columns:
                df = df.copy()
                df["Abbreviation"] = df["Abbreviation"].fillna("").astype(str).str.upper()
            else:
                df = df.copy()
                df["Abbreviation"] = ""

            for code in driver_codes:
                row = df[df["Abbreviation"] == code]
                if row.empty:
                    continue
                race_row = row.iloc[0]
                points_value = race_row.get("Points", 0)
                points = 0.0 if pd.isna(points_value) else float(points_value)
                if "Points" not in race_row.index or pd.isna(points_value):
                    return {"error": "В протоколе отсутствуют подтверждённые очки. Обновите сравнение позже."}
                round_points[code] = points

                grid = race_row.get(
                    "GridPosition",
                    race_row.get("Grid", None),
                )
                if grid is not None and not pd.isna(grid):
                    try:
                        grid_positions[code] = int(float(grid))
                    except (TypeError, ValueError):
                        pass

        for code in driver_codes:
            histories[code].append(round_points[code])

        best_points = max(round_points.values(), default=0)
        if best_points > 0:
            for code, points in round_points.items():
                if points == best_points:
                    race_wins[code] += 1

        # Direct qualifying results take precedence over the race grid.
        qualifying_positions: dict[str, int] = {}
        if not isinstance(quali_payload, Exception):
            q_rows = []
            if isinstance(quali_payload, tuple) and len(quali_payload) >= 2:
                q_rows = quali_payload[1] or []
            elif isinstance(quali_payload, list):
                q_rows = quali_payload
            for q_row in q_rows:
                code = str(q_row.get("driver", "")).upper()
                if code not in histories:
                    continue
                try:
                    qualifying_positions[code] = int(q_row.get("position"))
                except (TypeError, ValueError):
                    continue

        # Starting grid penalties must not masquerade as qualifying results.
        positions_for_comparison = qualifying_positions
        if all(code in positions_for_comparison for code in driver_codes):
            quali_samples += 1
            best_position = min(positions_for_comparison.values())
            for code, position in positions_for_comparison.items():
                if position == best_position:
                    quali_wins[code] += 1

    return {
        "labels": labels,
        "series": [
            {
                "code": code,
                "history": histories[code],
                "race_wins": race_wins[code],
                "quali_wins": quali_wins[code],
                "quali_samples": quali_samples,
                "total_points": championship_points[code],
                "average_points": (
                    round(sum(histories[code]) / len(histories[code]), 3)
                    if histories[code]
                    else 0
                ),
            }
            for code in driver_codes
        ],
    }


@web_app.get("/api/compare/multi")
async def api_compare_multi(
    drivers: str = Query(..., min_length=1),
    season: int = Query(2026),
):
    """Compare one or more season drivers in a single data load."""
    driver_codes = list(
        dict.fromkeys(
            code.strip().upper()
            for code in drivers.split(",")
            if code.strip()
        )
    )
    if not driver_codes:
        raise HTTPException(status_code=400, detail="Выберите хотя бы одного пилота")
    if len(driver_codes) > 30:
        raise HTTPException(status_code=400, detail="Слишком много пилотов для сравнения")
    return await _build_driver_comparison(driver_codes, season)


@web_app.get("/api/compare")
async def api_compare(d1: str, d2: str, season: int = 2026):
    """Backward-compatible pair comparison for existing clients."""
    codes = [d1.strip().upper(), d2.strip().upper()]
    payload = await _build_driver_comparison(codes, season)
    if payload.get("error"):
        return payload
    series = payload["series"]
    return {
        "labels": payload["labels"],
        "q_score": [series[0]["quali_wins"], series[1]["quali_wins"]],
        "data1": {
            "code": series[0]["code"],
            "history": series[0]["history"],
            "color": "#ff8700",
        },
        "data2": {
            "code": series[1]["code"],
            "history": series[1]["history"],
            "color": "#00d2be",
        },
    }


# Маппинг названий команд: Ergast/API -> возможные FastF1 TeamName
TEAM_NAME_ALIASES: dict[str, tuple[str, ...] | list[str]] = {
    RED_BULL_NAME: RED_BULL_ALIASES,
    "RB F1 Team": ["Racing Bulls", "Visa Cash App RB", "Racing Bulls Honda RBPT", "RB", "Visa Cash App Racing Bulls"],
    "Alpine F1 Team": ["Alpine"],
    "Sauber": ["Stake F1 Team Kick Sauber", "Kick Sauber", "Alfa Romeo Sauber", "Sauber", "Stake F1 Team"],
}


def _team_matches(selected: str, row_value: str) -> bool:
    """Проверяет, соответствует ли выбранная команда значению из результатов гонки."""
    if not selected or (row_value is None or (isinstance(row_value, float) and pd.isna(row_value))):
        return False
    sel = str(selected).strip().lower()
    row = str(row_value).strip().lower()
    if sel == row:
        return True
    if sel in row or row in sel:
        return True
    aliases = TEAM_NAME_ALIASES.get(selected.strip(), [])
    for alias in aliases:
        if alias.strip().lower() == row:
            return True
        if alias.strip().lower() in row or row in alias.strip().lower():
            return True
    return False


def _team_points_for_comparison(df: pd.DataFrame, team_name: str) -> float:
    """Return one constructor's points from a race result table."""
    if df is None or isinstance(df, Exception) or df.empty:
        return 0.0
    col = "TeamName" if "TeamName" in df.columns else "Constructor"
    if col not in df.columns:
        return 0.0
    mask = df[col].apply(lambda value: _team_matches(team_name, value))
    team_rows = df[mask]
    if team_rows.empty:
        return 0.0
    pts_col = "Points" if "Points" in df.columns else ("points" if "points" in df.columns else None)
    points = team_rows[pts_col].fillna(0).astype(float).sum() if pts_col else 0
    if pts_col is None and "Position" in team_rows.columns:
        for position in team_rows["Position"]:
            if position is not None and pd.notna(position):
                try:
                    points += points_for_race_position(int(position))
                except (TypeError, ValueError):
                    pass
    return float(points)


async def _build_team_comparison(team_names: list[str], season: int):
    """Load a season once and build comparison series for any number of teams."""
    schedule = await get_season_schedule_short_async(season)
    if not schedule:
        return {"error": f"Нет расписания на {season} год"}

    now = datetime.now(timezone.utc)
    passed_races = _get_passed_races(schedule, now)

    if not passed_races:
        return {"error": f"В {season} году ещё не было прошедших гонок для сравнения."}

    labels: list[str] = []
    tasks = []
    for race in passed_races:
        round_num = race["round"]
        labels.append(race.get("event_name", f"Этап {round_num}").replace(" Grand Prix", "").replace("Gp", ""))
        tasks.append(get_race_results_async(season, round_num))

    results = await asyncio.gather(*tasks, return_exceptions=True)
    if any(not isinstance(frame, pd.DataFrame) or frame.empty or not ({"Points", "points"} & set(frame.columns)) for frame in results):
        return {"error": "Часть протоколов гонок недоступна. Обновите сравнение позже."}
    standings = await get_constructor_standings_async(season, None)
    if standings is None or standings.empty:
        return {"error": "Официальный зачёт команд недоступен. Попробуйте позже."}
    championship_points = {}
    for name in team_names:
        matches = standings[standings["constructorName"].apply(lambda value: _team_matches(name, value))]
        if len(matches) != 1 or pd.isna(matches.iloc[0].get("points")):
            return {"error": "Не для всех выбранных команд доступны очки официального зачёта."}
        championship_points[name] = float(matches.iloc[0]["points"])
    histories: dict[str, list[float]] = {name: [] for name in team_names}
    race_wins: dict[str, int] = {name: 0 for name in team_names}

    for df in results:
        round_points = {
            name: (
                _team_points_for_comparison(df, name)
                if isinstance(df, pd.DataFrame)
                else 0.0
            )
            for name in team_names
        }
        for name, points in round_points.items():
            histories[name].append(points)
        best_points = max(round_points.values(), default=0)
        if best_points > 0:
            for name, points in round_points.items():
                if points == best_points:
                    race_wins[name] += 1

    return {
        "labels": labels,
        "series": [
            {
                "code": name,
                "history": histories[name],
                "race_wins": race_wins[name],
                "quali_wins": 0,
                "total_points": championship_points[name],
                "average_points": (
                    round(sum(histories[name]) / len(histories[name]), 3)
                    if histories[name]
                    else 0
                ),
            }
            for name in team_names
        ],
    }


@web_app.get("/api/compare/teams/multi")
async def api_compare_teams_multi(
    teams: str = Query(..., min_length=1),
    season: int = Query(...),
):
    """Compare one or more constructors in a single data load."""
    team_names = list(
        dict.fromkeys(
            name.strip()
            for name in teams.split(",")
            if name.strip()
        )
    )
    if not team_names:
        raise HTTPException(status_code=400, detail="Выберите хотя бы одну команду")
    if len(team_names) > 20:
        raise HTTPException(status_code=400, detail="Слишком много команд для сравнения")
    return await _build_team_comparison(team_names, season)


@web_app.get("/api/compare/teams")
async def api_compare_teams(c1: str, c2: str, season: int = Query(...)):
    """Backward-compatible pair constructor comparison."""
    payload = await _build_team_comparison([c1.strip(), c2.strip()], season)
    if payload.get("error"):
        return payload
    series = payload["series"]
    return {
        "labels": payload["labels"],
        "q_score": [0, 0],
        "data1": {
            "code": series[0]["code"],
            "history": series[0]["history"],
            "color": "#ff8700",
        },
        "data2": {
            "code": series[1]["code"],
            "history": series[1]["history"],
            "color": "#00d2be",
        },
    }


# Модель для принятия данных с фронтенда (до catch-all, чтобы эндпоинты матчились)
class NotificationToggle(BaseModel):
    is_enabled: bool


@web_app.get("/api/settings/notifications")
async def get_notifications(user_id: int = Depends(get_current_user_id)):
    settings = await get_user_settings(user_id)
    return {"is_enabled": settings.get("notifications_enabled", False)}


@web_app.post("/api/settings/notifications")
async def update_notifications(data: NotificationToggle, user_id: int = Depends(get_current_user_id)):
    await update_user_setting(user_id, "notifications_enabled", int(data.is_enabled))
    return {"status": "ok", "is_enabled": data.is_enabled}


@web_app.get("/{full_path:path}")
async def serve_mpa_or_static(full_path: str):
    # 1. Если это запрос к API - выдаем 404 (чтобы не отдавать HTML вместо данных)
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API route not found")

    root = WEB_DIR.resolve()
    for relative in (full_path, f"{full_path}.html", "index.html"):
        try:
            path = (root / relative).resolve()
            if not path.is_relative_to(root):
                raise HTTPException(404, "Page not found")
            if path.is_file():
                return FileResponse(str(path))
        except (ValueError, RuntimeError, OSError):
            raise HTTPException(404, "Page not found") from None
    raise HTTPException(404, "Page not found")
