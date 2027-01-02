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
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
from pydantic import BaseModel, Field, field_validator
from app.api.games_api import router as games_router
from app.team_identity import RED_BULL_ALIASES, RED_BULL_NAME, favorite_team_name

# run_web.py imports this module directly, so load local configuration before
# app.db and authentication services read environment variables.
load_dotenv()

from app.db import (
    db,
    get_favorites_for_user_id, toggle_favorite_team as toggle_saved_team,
    get_user_settings, update_user_setting, get_or_create_user,
    save_race_vote_for_user_id, save_driver_vote_for_user_id, get_votes_for_user_id, get_race_vote_stats, get_driver_vote_stats,
    get_driver_vote_round_winners,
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
    cache_result,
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
from app.services import public_stats, published_calendar as calendars
from app.services.classification import confirmed_positions, finite_number, points_confirmed
from app.services.race_schedule import (
    build_next_race_payload, last_completed_race, latest_started_weekend_round, parse_utc_iso,
)
from app.services.admin_feedback_service import send_admin_feedback
from app.services import prediction_bets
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
from app.utils.singleflight import SingleFlight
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
web_app.include_router(games_router)
from app.api.boosty_api import router as boosty_router
web_app.include_router(boosty_router)
from app.api.user_profiles_api import router as user_profiles_router
web_app.include_router(user_profiles_router)
from app.api.hub_api import router as hub_router
web_app.include_router(hub_router)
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
    """Container/load-balancer readiness probe with a database query."""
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
    standings_season: int | None = None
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
    timezone: str = Field(min_length=1, max_length=128)
    notify_before: int = Field(strict=True)
    notifications_enabled: bool = False
    reminder_sessions: Optional[int] = Field(default=None, ge=0, le=31, strict=True)
    results_spoiler: Optional[bool] = None
    notification_topics: Optional[int] = Field(default=None, ge=0, le=31, strict=True)
    notification_channel: Literal["telegram", "web", "inbox"] | None = None
    race_recap_enabled: Optional[bool] = Field(default=None, strict=True)
    notify_before_minutes: Optional[List[int]] = Field(default=None, max_length=5)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError, OSError):
            raise ValueError("Выберите действующий часовой пояс.") from None
        return value

    @field_validator("notify_before")
    @classmethod
    def validate_legacy_interval(cls, value):
        from app.session_reminders import interval_mask
        interval_mask([value])
        return value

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
    # Older clients omit the stage. New forms identify the event they displayed.
    season: Optional[int] = None
    round: Optional[int] = None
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
    bets: dict[str, prediction_bets.Wager] = Field(default_factory=dict, max_length=12)
    bet_version: int | None = None
    draft_version: int | None = None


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
    _check_notification_channel(settings.channel, preference["telegram_id"])
    await save(user_id, **settings.model_dump(exclude_unset=True))
    return {"status": "ok"}


def _check_notification_channel(channel, telegram_id):
    if channel == "telegram" and not telegram_id:
        raise HTTPException(409, "Для уведомлений в Telegram сначала привяжите аккаунт.")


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


@web_app.get("/api/v1/session-timeline")
async def session_timeline():
    """Public race clock shared with WidgetKit. Contains no account state."""
    from app.services.session_alerts import session_timeline as timeline
    return await timeline()


@web_app.get("/api/v1/live-timing")
async def api_live_timing(response: Response):
    from app.services.live_timing import current_timing
    response.headers["Cache-Control"] = "no-store"
    return await current_timing()


@web_app.get("/api/v1/live-telemetry")
async def api_live_telemetry(response: Response):
    from app.services.live_telemetry import current_telemetry
    response.headers["Cache-Control"] = "no-store"
    return await current_telemetry()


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
    from app.services.companion import join_web_inbox
    from app.session_reminders import interval_mask
    minutes = settings.notify_before_minutes
    mask = interval_mask(minutes) if minutes is not None else None
    legacy = minutes[0] if minutes else settings.notify_before
    async with db.transaction() as conn:
        async with conn.execute("SELECT telegram_id FROM users WHERE id=? AND archived_at IS NULL", (user_id,)) as cursor:
            account = await cursor.fetchone()
        if account is None:
            raise HTTPException(404, "Account not found")
        _check_notification_channel(settings.notification_channel, account["telegram_id"])
        if settings.notification_channel in ("inbox", "web"):
            await join_web_inbox(conn, user_id)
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
async def api_prediction_current(response: Response, user_id: int = Depends(get_prediction_user_id)):
    response.headers["Cache-Control"] = "private, no-store"
    context = await get_prediction_context()
    profile = await get_prediction_profile(user_id)
    drivers = await get_prediction_drivers(int(context.get("season") or datetime.now(timezone.utc).year))
    if db.conn is None:
        await db.connect()
    # Read the revision first so a concurrent write can only make this form stale.
    draft = await prediction_bets.draft(db.conn, user_id, (context["season"], context["round"])) if context.get("is_open") else None
    prediction = None
    if context.get("round") is not None:
        prediction = await get_user_prediction(user_id, context["season"], context["round"])
    return {
        **context,
        "profile": profile,
        "betting": await prediction_bets.board(user_id, context),
        "draft": draft,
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


@web_app.post("/api/predictions/draft")
async def api_prediction_draft(data: prediction_bets.Draft, user_id: int = Depends(get_prediction_user_id)):
    return {"version": await prediction_bets.save_draft(user_id, await get_prediction_context(), data)}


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
    if ((data.season is not None and data.season != context["season"]) or
            (data.round is not None and data.round != context["round"])):
        raise HTTPException(409, "Этап изменился. Обновите страницу и проверьте прогноз.")
    if not context.get("is_open"):
        detail = ("Приём прогнозов закрыт: гонка уже началась" if context.get('race_day_exception')
                  else "Приём прогнозов закрыт: квалификация уже началась")
        raise HTTPException(status_code=409, detail=detail)
    if data.bets and (not data.season or not data.round or data.draft_version is None):
        raise HTTPException(422, "Для ставок укажите этап и версию прогноза")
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
            data.model_dump(exclude={"season", "round"}),
            allowed_driver_codes=allowed_codes,
            require_sprint=bool(context.get("has_sprint")),
            championship_context=title_context,
            betting_context=context,
            deadline_utc=context.get('deadline_utc'),
            sprint_deadline_utc=context.get('sprint_deadline_utc'),
        )
    except ValueError as exc:
        from app.services.prediction_service import PredictionWindowClosed
        if isinstance(exc, PredictionWindowClosed):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Forward only a confirmed save, never a forecast's selections or an account ID.
    from app.services.posthog_bridge import confirmed_prediction
    from app.privacy import analytics_allowed
    if analytics_allowed(request):
        await confirmed_prediction(db, request.cookies.get('turbotears_visitor', ''), user_id,
                                   context['season'], context['round'])
    return {"status": "ok", "prediction": _serialize_prediction(prediction)}


@web_app.get("/api/predictions/leaderboard")
async def api_prediction_leaderboard(user_id: int = Depends(get_prediction_user_id),
                                    season: int | None = Query(None, ge=1950, le=2100)):
    return {**await get_prediction_leaderboard(season), "current_user_id": user_id}


@web_app.get("/api/predictions/shared/{participant}/{season}/{round_num}")
async def shared_review(participant: int, season: int, round_num: int, response: Response,
                        user_id: int = Depends(get_prediction_user_id)):
    from app.services.prediction_service import get_personal_prediction_review
    response.headers["Cache-Control"] = "private, no-store"
    allowed = await (await db.conn.execute("""
        SELECT 1 FROM fan_preferences f JOIN users u ON u.id=f.user_id
        JOIN race_predictions rp ON rp.user_id=f.user_id
        JOIN prediction_round_results r ON r.season=rp.season AND r.round=rp.round
        WHERE f.user_id=? AND f.publish_results=1 AND u.archived_at IS NULL
          AND rp.season=? AND rp.round=? AND rp.points IS NOT NULL AND r.winner_driver IS NOT NULL
    """, (participant,season,round_num))).fetchone()
    if not allowed:
        raise HTTPException(404)
    return await get_personal_prediction_review(participant,season,round_num)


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
    if db.conn is None:
        await db.connect()
    tickets = await prediction_bets.tickets(db.conn, user_id, (season, round_num))
    return {**review, "bets": tickets} if tickets else review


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
    data: AdminFeedbackRequest, request: Request,
    user_id: Optional[int] = Depends(get_optional_user_id),
):
    from app.services.hub import enabled
    from app.api.auth_api import COOKIE_NAME
    if enabled('tickets') and (user_id or request.cookies.get(COOKIE_NAME) or request.headers.get('authorization')):
        # Legacy clients retain a working contact endpoint. Revalidate CSRF for signed-in writes.
        from app.services.support import submit
        uid=await get_prediction_user_id(request,request.headers.get('x-telegram-init-data'),
            request.headers.get('authorization'),request.headers.get('x-csrf-token'),request.cookies.get(COOKIE_NAME))
        key=hashlib.sha256(data.message.encode()).hexdigest()
        tid=await submit(uid,'legacy:'+key+':'+str(int(datetime.now(timezone.utc).timestamp()/60)),category='other',body=data.message)
        return {'status':'sent','id':tid}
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

        weekend = await _public_weekend(current_season, round_num)
        sessions = weekend.get("sessions") if weekend else None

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


@web_app.get("/api/seasons")
async def api_seasons():
    year = datetime.now(timezone.utc).year
    return {"current": year, "latest": calendars.latest_year(year)}


@web_app.get("/api/season")
async def api_season(
        season: Optional[int] = Query(None),
        completed_only: bool = Query(False),
        session_type: str = Query("race"),
):
    if season is None:
        season = datetime.now().year
    snapshot = await asyncio.to_thread(calendars.calendar, season) if season in calendars.PUBLISHED else None
    races = calendars.races(snapshot) if snapshot else await public_stats.schedule_for_display(season, get_season_schedule_short_async)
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
            if r.get("is_cancelled"):
                return False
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
                if r.get("sprint_qualifying_status") == "cancelled":
                    return False
                dt = _parse_session_dt(r.get("sprint_quali_start_utc")) or _parse_session_dt(r.get("quali_start_utc"))
            elif st in ("practice", "practices", "fp"):
                dt = (
                    _parse_session_dt(r.get("practice1_start_utc"))
                    or _parse_session_dt(r.get("first_session_start_utc"))
                )
            else:
                dt = _parse_session_dt(r.get("race_start_utc"))

            if dt is not None or snapshot:
                return dt is not None and dt <= now_utc

            # Fallback для старых/неполных расписаний
            date_str = r.get("date")
            if date_str:
                try:
                    return datetime.fromisoformat(date_str).date() <= now_utc.date()
                except Exception:
                    return False
            return False

        races = [r for r in races if _is_passed(r)]
    if races:
        from app.services.reminder_status import with_published_finish
        now = datetime.now(timezone.utc)
        races = [await with_published_finish(event, season, now) for event in races]
    result = {"season": season, "races": races}
    if snapshot:
        result.update(synced_at=snapshot.get("synced_at"), verified=snapshot["verified"])
    return result


# --- Голосования ---

class VoteRound(BaseModel):
    season: int = Field(ge=1950, le=2100)
    round: int = Field(ge=1, le=40)


class RaceVoteRequest(VoteRound):
    rating: int


class DriverVoteRequest(VoteRound):
    driver_code: str = Field(pattern=r"^[A-Z]{3}$")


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
    from app.services.reminder_status import session_phase, with_published_finish
    event = await with_published_finish(event, body.season, now)
    if now < start or session_phase(event, "race", now)[0] != "finished":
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


async def _public_weekend(season, round_number, *, details=False):
    """Prefer the reviewed timetable, then the worker's most recent archive."""
    if season in calendars.PUBLISHED:
        return await asyncio.to_thread(calendars.details, season, round_number)

    def find_event(schedule):
        return next((row for row in schedule or [] if str(row.get("round")) == str(round_number)), None)

    schedule = await public_stats.read(season, "schedule")
    if not schedule:
        await public_stats.request_season(season)
    event = find_event(schedule)
    if not event:
        if not details:
            return {"sessions": await asyncio.to_thread(get_weekend_schedule, season, round_number) or []}
        full = await get_event_details_async(season, round_number)
        if full:
            return full
        event = find_event(await public_stats.schedule_for_display(season, get_season_schedule_short_async))
        if not event:
            return None

    sessions = public_stats.archived_sessions(event)
    # Older providers may have published a date but no individual session times.
    if sessions is None:
        sessions = await asyncio.to_thread(get_weekend_schedule, season, round_number) or []
    return {
        "round": round_number,
        "event_name": event.get("event_name") or f"Round {round_number}",
        "official_name": event.get("official_name") or event.get("event_name") or "",
        "country": event.get("country") or "",
        "location": event.get("location") or "",
        "event_format": event.get("event_format") or "",
        "sessions": sessions,
    }


@web_app.get("/api/weekend-schedule", response_model=ScheduleResponse)
async def api_weekend_schedule(
        season: Optional[int] = Query(None),
        round_number: int = Query(..., description="Номер этапа"),
):
    # Убрали user_id. Возвращаем как было.
    if season is None:
        season = datetime.now().year

    weekend = await _public_weekend(season, round_number)
    raw_sessions = weekend["sessions"] if weekend else []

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


async def _public_standings(kind, season, round_number=None):
    frame = await public_stats.read(season, kind, "" if round_number is None else round_number)
    if frame is None and round_number is None:
        frame = await public_stats.read(season, kind, "unpublished")
    if frame is not None:
        return frame
    await public_stats.request_season(season)
    loader = get_driver_standings_async if kind == "drivers" else get_constructor_standings_async
    return await loader(season, round_number)


@web_app.get("/api/drivers")
async def api_drivers(
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None),
        user_id: int | None = Depends(get_optional_voter_id),
):

    if season is None:
        season = datetime.now().year

    df = await _public_standings("drivers", season, round_number)

    if df.empty:
        return {"season": season, "round": round_number, "drivers": [], "preseason": False}

    preseason = bool(df.attrs.get("preseason", False))
    if "position" in df.columns and not preseason:
        df = sort_standings_zero_last(df)
        df["position"] = pd.to_numeric(df["position"], errors="coerce")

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
            "position": None if preseason else getattr(row, "position", ""),
            "points": getattr(row, "points", 0),
            "code": driver_code,
            "name": f"{getattr(row, 'givenName', '')} {getattr(row, 'familyName', '')}",
            "is_favorite": driver_code in favorite_drivers,
            "number": getattr(row, "permanentNumber", "") or "",
            "constructorId": getattr(row, "constructorId", "") or "",
            "constructorName": getattr(row, "constructorName", "") or "",
            "driverId": driver_id,
        })

    return {"season": season, "round": df.attrs.get("round", round_number), "drivers": results, "preseason": preseason}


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

    prepared = await public_stats.driver_profile(season, did, code_str)
    if prepared is not None:
        return prepared
    await public_stats.request_season(season)
    basic = await public_stats.roster_profile(season, "driver", did, code_str)
    if basic:
        return basic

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
    details = await public_stats.read(season, "constructor", cid)
    if details is None:
        await public_stats.request_season(season)
        details = await public_stats.roster_profile(season, "constructor", cid)
    if details is None:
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

    df = await _public_standings("constructors", season, round_number)

    if df.empty:
        return {"season": season, "round": round_number, "constructors": [], "preseason": False}

    preseason = bool(df.attrs.get("preseason", False))
    if "position" in df.columns and not preseason:
        df = sort_standings_zero_last(df)
        df["position"] = pd.to_numeric(df["position"], errors="coerce")

    df = df.fillna("")

    favorite_teams = set()
    if user_id:
        _, favorite_teams = await get_favorites_for_user_id(user_id)

    results = []
    for row in df.itertuples(index=False):
        team_name = getattr(row, "constructorName", "")
        results.append({
            "position": None if preseason else getattr(row, "position", ""),
            "points": getattr(row, "points", 0),
            "name": team_name,
            "constructorId": getattr(row, "constructorId", "") or "",
            "is_favorite": favorite_team_name(team_name) in favorite_teams
        })

    return {"season": season, "round": df.attrs.get("round", round_number), "constructors": results, "preseason": preseason}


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
        if event.get("is_cancelled") or event.get("qualifying_status") == "cancelled":
            continue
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


async def _classification_favorites(user_id: int | None) -> tuple[set[str], set[str]]:
    if user_id is None:
        return set(), set()
    drivers, teams = await get_favorites_for_user_id(user_id)
    return {str(code).strip().upper() for code in drivers}, set(teams)


def _result_text(value) -> str:
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip()
    return "" if text.lower() in {"nan", "nat", "none", "-", "—"} else text


def _result_time(raw, position, winner_elapsed, sprint) -> str | None:
    if raw is None or pd.isna(raw):
        return None
    if not isinstance(raw, (pd.Timedelta, timedelta)):
        text = _result_text(raw)
        if not text or text.startswith("+"):
            return text or None
        try:
            if position == 1 and ":" in text and "days" not in text:
                return text
            raw = pd.to_timedelta(text) if ":" in text else timedelta(seconds=float(text))
        except (ValueError, TypeError, OverflowError):
            return None
    total = raw.total_seconds()
    if total <= 0 or not math.isfinite(total):
        return None
    if position > 1:
        # FastF1 supplies a gap. Some historical providers supply elapsed race times.
        if not sprint and winner_elapsed is not None and total >= 3600:
            total -= winner_elapsed
        if total < 0:
            return None
        return f"+{total:.3f}" if sprint else f"+{total:.3f} с"
    hours, minutes = int(total // 3600), int(total // 60) % 60
    seconds = total % 60
    return f"{hours}:{minutes:02d}:{seconds:06.3f}" if hours else f"{minutes}:{seconds:06.3f}"


def _build_race_results(df: pd.DataFrame, fav_drivers: set, fav_teams: set, *, sprint=False) -> tuple[list[dict], bool]:
    """Serialize a classification without manufacturing missing points or times."""
    results = []
    data_incomplete = not points_confirmed(df)
    if "Position" not in df:
        return [], True
    df = df.sort_values("Position", key=lambda column: pd.to_numeric(column, errors="coerce"))
    winner_elapsed = None
    for row in df.itertuples(index=False):
        pos = _optional_grid_position(row.Position)
        if pos is None:
            data_incomplete = True
            continue
        code = _result_text(getattr(row, "Abbreviation", None)) or _result_text(getattr(row, "DriverNumber", None))
        given = _result_text(getattr(row, "FirstName", None))
        family = _result_text(getattr(row, "LastName", None))
        full_name = f"{given} {family}".strip() or code
        if not code or "?" in code or "?" in full_name:
            data_incomplete = True
        team = _result_text(getattr(row, "TeamName", None))
        status = _result_text(getattr(row, "Status", None))
        raw_time = getattr(row, "Time", None)
        if status.casefold() in {"retired", "dnf", "dns", "dsq", "did not start", "disqualified", "withdrawn"}:
            raw_time = None
        if pos == 1 and isinstance(raw_time, (pd.Timedelta, timedelta)) and pd.notna(raw_time):
            if raw_time.total_seconds() >= 3600:
                winner_elapsed = raw_time.total_seconds()
        time_text = _result_time(raw_time, pos, winner_elapsed, sprint)
        points = finite_number(getattr(row, "Points", getattr(row, "points", None)))
        complete = getattr(row, "DataComplete", True)
        if pd.isna(complete) or not complete:
            points = None
        laps = finite_number(getattr(row, "Laps", getattr(row, "NumberOfLaps", None)))
        results.append({
            "position": pos,
            "code": code,
            "name": full_name,
            "team": team,
            "points": points,
            "time": time_text if pos == 1 else None,
            "gap": time_text if pos > 1 else None,
            "status": status or None,
            **({"laps": int(laps)} if laps is not None and laps >= 0 and laps.is_integer() else {}),
            "grid_position": _optional_grid_position(getattr(row, "GridPosition", None)),
            "is_favorite_driver": code.upper() in fav_drivers,
            "is_favorite_team": any(_team_matches(name, team) for name in fav_teams),
        })
    return results, data_incomplete


def _optional_grid_position(value):
    number = finite_number(value)
    return int(number) if number is not None and number.is_integer() and number > 0 else None


@web_app.get("/api/race-impact")
async def api_race_impact(season: int = Query(ge=1950, le=2100), round_num: int = Query(ge=1, le=40)):
    """Standings movement is based on official before/after tables, not guesses."""
    if round_num == 1:
        return {"changes": [], "note": "Первый этап сезона — предыдущего зачёта нет."}
    before, after = await asyncio.gather(_public_standings("drivers", season, round_num - 1),
                                         _public_standings("drivers", season, round_num))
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


def _unstarted_session(season, event, kind, now):
    # Historical providers may only know the race date. Published seasons have exact starts.
    status_key = kind.replace("quali", "qualifying") + "_status"
    if event and (event.get("is_cancelled") or event.get(status_key) == "cancelled"):
        return True
    if season not in calendars.PUBLISHED:
        return False
    start = parse_utc_iso(event.get(f"{kind}_start_utc")) if event else None
    return not start or start > now


async def _public_session(season, number, kind, *, prepared_only=False):
    prepared = await public_stats.read(season, kind, number)
    if prepared_only or prepared is not None:
        return prepared
    await public_stats.request_season(season)
    if kind == "race":
        return await get_race_results_async(season, number)
    if kind == "sprint":
        return await get_sprint_results_async(season, number)
    if kind == "quali":
        return await get_quali_for_round_async(season, number, limit=100)
    if kind == "sprint_quali":
        return await get_sprint_quali_results_async(season, number, limit=100)
    return await get_practice_results_async(season, number, int(kind[-1]), limit=100)


def _classification_top(kind, round_num, value):
    if kind in {"race", "sprint"}:
        if not points_confirmed(value) or not {"Abbreviation", "Position"}.issubset(value):
            return []
        positions = confirmed_positions(zip(value["Position"], value["Abbreviation"]))
    else:
        if kind == "quali":
            matched, value = value
            if matched != round_num:
                return []
        positions = confirmed_positions((row.get("position"), row.get("driver")) for row in value or [])
    top = []
    for place in (1, 2, 3):
        if place not in positions:
            break
        top.append(positions[place])
    return top


@cache_result(ttl=120, key_prefix="latest_result_v1", is_complete=lambda result: bool(result["session"]))
async def _latest_result(season: int):
    now = datetime.now(timezone.utc)
    async def top_three(year, event, session, practice, *, prepared_only):
        kind = f"practice{practice}" if practice else session.replace("-", "_")
        try:
            value = await _public_session(year, event["round"], kind, prepared_only=prepared_only)
            top = _classification_top(kind, event["round"], value) if value is not None else []
        except Exception:
            return None
        if top:
            return {"season": year, "round": event["round"], "session": session, "practice": practice,
                    "race_name": event.get("event_name"), "top": top}

    cold = []
    for year in (season, season - 1):
        candidates = []
        for event in await public_stats.schedule_for_display(year, get_season_schedule_short_async) or []:
            if not event.get("round") or event.get("is_testing") or event.get("is_cancelled"):
                continue
            for kind in ("race", "quali", "sprint", "sprint_quali", "practice1", "practice2", "practice3"):
                status_key = kind.replace("quali", "qualifying") + "_status"
                if event.get(status_key) == "cancelled":
                    continue
                start = parse_utc_iso(event.get(kind + "_start_utc"))
                practice = int(kind[-1]) if kind.startswith("practice") else None
                # The practice provider also returns live laps before the session ends.
                if start and start <= now - timedelta(minutes=60 if practice else 0):
                    slug = "practice" if practice else kind.replace("_", "-")
                    candidates.append((start, event, slug, practice))
        for _, event, session, practice in sorted(candidates, key=lambda item: item[0], reverse=True):
            if len(cold) < 3:
                cold.append((year, event, session, practice))
            result = await top_three(year, event, session, practice, prepared_only=True)
            if result:
                return result
    # In the first weekend of a season the latest publication can still be
    # last year's finale. Exhaust both archives before trying a live source.
    for values in cold:
        result = await top_three(*values, prepared_only=False)
        if result:
            return result
    return {"season": season, "round": None, "session": None, "practice": None, "race_name": None, "top": []}


@web_app.get("/api/latest-result")
async def api_latest_result():
    return await _latest_result(datetime.now(timezone.utc).year)


@web_app.get("/api/race-results")
async def api_race_results(
        user_id: Optional[int] = Depends(get_optional_voter_id),
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None, alias="round"),
):
    if season is None:
        season = datetime.now().year

    schedule = await public_stats.schedule_for_display(season, get_season_schedule_short_async)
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
        if _unstarted_session(season, race_info, "race", now):
            return {"results": [], "race_info": race_info, "season": season, "round": round_num}
        df = await _public_session(season, round_num, "race")
    else:
        for r in schedule:
            if r.get("is_cancelled") or not r.get("race_start_utc"):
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

        latest_completed_round = await public_stats.latest_round(season, "race", completed_rounds) or completed_rounds[-1]
        # "Latest" means the newest available classification, even during a new weekend.
        round_num = latest_completed_round
        race_info = next((r for r in schedule if r.get("round") == round_num), None)
        df = await _public_session(season, round_num, "race")

        if df is None or df.empty:
            # UX fallback: если у последнего завершенного этапа пусто, ищем ближайший предыдущий с данными.
            for rn in reversed(completed_rounds[:-1]):
                candidate_df = await _public_session(season, rn, "race")
                if candidate_df is not None and not candidate_df.empty:
                    round_num = rn
                    race_info = next((r for r in schedule if r.get("round") == rn), None)
                    df = candidate_df
                    break

    if df is None or df.empty:
        return {"results": [], "race_info": race_info, "season": season, "round": round_num}

    fav_drivers, fav_teams = await _classification_favorites(user_id)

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
                candidate_df = await _public_session(season, rn, "race")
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
        user_id: Optional[int] = Depends(get_optional_voter_id),
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None, alias="round"),
):
    if season is None:
        season = datetime.now().year
    schedule = await public_stats.schedule_for_display(season, get_season_schedule_short_async)
    if not schedule:
        return {"results": [], "race_info": None, "season": season, "round": None}

    now_utc = datetime.now(timezone.utc)
    if round_number is not None:
        round_num = round_number
        race_info = next((r for r in schedule if r.get("round") == round_num), None)
        if not _is_sprint_weekend_event(race_info) or _unstarted_session(season, race_info, "sprint", now_utc):
            return {"results": [], "race_info": race_info, "season": season, "round": round_num}
        df = await _public_session(season, round_num, "sprint")
        if df is None or df.empty:
            return {"results": [], "race_info": race_info, "season": season, "round": round_num}
    else:
        passed_rounds = []
        for r in schedule:
            if r.get("is_cancelled") or r.get("sprint_status") == "cancelled" or not _is_sprint_weekend_event(r):
                continue
            try:
                if r.get("sprint_start_utc"):
                    sprint_dt = datetime.fromisoformat(r["sprint_start_utc"])
                    if sprint_dt.tzinfo is None:
                        sprint_dt = sprint_dt.replace(tzinfo=timezone.utc)
                    if sprint_dt <= now_utc:
                        passed_rounds.append(r["round"])
                    continue
                if season in calendars.PUBLISHED:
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
        prepared = await public_stats.latest_round(season, "sprint", passed_rounds)
        for rn in ([prepared] if prepared else reversed(passed_rounds)):
            sprint_df = await _public_session(season, rn, "sprint")
            if sprint_df is not None and not sprint_df.empty:
                round_num = rn
                df = sprint_df
                break

        if round_num is None or df.empty:
            return {"results": [], "race_info": None, "season": season, "round": None}


        race_info = next((r for r in schedule if r.get("round") == round_num), None)

    fav_drivers, fav_teams = await _classification_favorites(user_id)

    results, data_incomplete = _build_race_results(df, fav_drivers, fav_teams, sprint=True)
    return {
        "season": season,
        "round": round_num,
        "race_info": race_info,
        "results": results,
        "data_incomplete": data_incomplete,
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
            **({"team": row["team"]} if row.get("team") else {}),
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
    if event.get("is_cancelled") or event.get(f"practice{session_number}_status") == "cancelled":
        return False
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
    user_id: Optional[int] = Depends(get_optional_voter_id),
    season: Optional[int] = Query(None),
    round_number: Optional[int] = Query(None, alias="round"),
    session_number: int = Query(1, alias="session", ge=1, le=3),
):
    if season is None:
        season = datetime.now().year
    schedule = await public_stats.schedule_for_display(season, get_season_schedule_short_async)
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
            if not race.get("is_cancelled") and 1 in _available_practice_sessions(race)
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

    if is_latest_request:
        eligible = [r["round"] for r in latest_candidates if session_number in _available_practice_sessions(r)
                    and _session_has_started(r, session_number, now_utc)]
        prepared = await public_stats.latest_round(season, f"practice{session_number}", eligible)
        if prepared and prepared != round_number:
            event = next(r for r in latest_candidates if r["round"] == prepared)
            round_number = prepared
            data_fallback = True
    available_sessions = _available_practice_sessions(event)
    if (
        event.get("is_cancelled") or session_number not in available_sessions
        or not _session_has_started(event, session_number, now_utc)
    ):
        results = []
    else:
        results = await _public_session(season, round_number, f"practice{session_number}")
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
            fallback_results = await _public_session(season, fallback_round, f"practice{session_number}")
            if fallback_results:
                event = fallback_event
                round_number = fallback_round
                available_sessions = fallback_sessions
                results = fallback_results
                data_fallback = True
                break

    favorite_drivers, favorite_teams = await _classification_favorites(user_id)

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
                "is_favorite_team": any(_team_matches(team, row.get("team")) for team in favorite_teams),
            }
            for row in results
        ],
    }


@web_app.get("/api/quali-results")
async def api_quali_results(
        user_id: Optional[int] = Depends(get_optional_voter_id),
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
    schedule = await public_stats.schedule_for_display(season, get_season_schedule_short_async)
    if round_number is not None:
        round_num = round_number
        event = next((r for r in schedule or [] if r.get("round") == round_num), None)
        if _unstarted_session(season, event, "quali", now_utc):
            return {"results": [], "race_info": event, "season": season, "round": round_num}
        try:
            round_num, q_results = await _public_session(season, round_number, "quali")
        except Exception:
            q_results = []
        base_payload = _build_quali_payload(season, round_num, schedule or [], q_results)
    else:
        cached = await get_cached_quali_results(season)
        scheduled_round = _get_latest_started_quali_round(schedule or [], now_utc)
        eligible = [r["round"] for r in schedule or [] if r.get("round") and not r.get("is_cancelled")
                    and r.get("qualifying_status") != "cancelled" and not r.get("is_testing")
                    and (start := parse_utc_iso(r.get("quali_start_utc"))) and start <= now_utc]
        prepared = await public_stats.latest_round(season, "quali", eligible)
        cached_round = (cached or {}).get("round")
        prefer_saved = (cached_round in eligible and cached.get("season") == season
                        and cached.get("results") and (cached_round > prepared if prepared else cached_round == scheduled_round))
        if prepared:
            scheduled_round = prepared
        elif scheduled_round is None and schedule and all(
                r.get("is_cancelled") or r.get("is_testing") or r.get("qualifying_status") == "cancelled"
                or ((start := parse_utc_iso(r.get("quali_start_utc"))) and start > now_utc) for r in schedule):
            return {"results": [], "race_info": None, "season": season, "round": None}
        exact_results: list[dict] = []
        if scheduled_round is not None and not prefer_saved:
            try:
                _, exact_results = await _public_session(season, scheduled_round, "quali")
            except Exception:
                exact_results = []

        if prefer_saved:
            base_payload = cached
        elif exact_results:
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

    fav_drivers, fav_teams = await _classification_favorites(user_id)
    if not fav_drivers and not fav_teams:
        return base_payload

    results_with_favs = []
    for row in base_payload.get("results", []):
        driver_code = str(row.get("driver", "")).upper()
        results_with_favs.append({
            **row,
            "is_favorite_driver": driver_code in fav_drivers,
            "is_favorite_team": any(_team_matches(team, row.get("team")) for team in fav_teams),
        })

    return {
        **base_payload,
        "results": results_with_favs,
    }


@web_app.get("/api/sprint-quali-results")
async def api_sprint_quali_results(
        user_id: Optional[int] = Depends(get_optional_voter_id),
        season: Optional[int] = Query(None),
        round_number: Optional[int] = Query(None, alias="round"),
):
    if season is None:
        season = datetime.now().year
    schedule = await public_stats.schedule_for_display(season, get_season_schedule_short_async)
    if not schedule:
        return {"results": [], "race_info": None, "season": season, "round": None}

    now_utc = datetime.now(timezone.utc)
    if round_number is not None:
        round_num = round_number
        race_info = next((r for r in schedule if r.get("round") == round_num), None)
        if not _is_sprint_weekend_event(race_info) or _unstarted_session(season, race_info, "sprint_quali", now_utc):
            return {"results": [], "race_info": race_info, "season": season, "round": round_num}
        sq_results = await _public_session(season, round_num, "sprint_quali")
        if not sq_results:
            return {"results": [], "race_info": race_info, "season": season, "round": round_num}
    else:
        passed_rounds = []
        for r in schedule:
            if r.get("is_cancelled") or r.get("sprint_qualifying_status") == "cancelled" or not _is_sprint_weekend_event(r):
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
                if season in calendars.PUBLISHED:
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
        prepared = await public_stats.latest_round(season, "sprint_quali", passed_rounds)
        for rn in ([prepared] if prepared else reversed(passed_rounds)):
            data = await _public_session(season, rn, "sprint_quali")
            if data:
                round_num = rn
                sq_results = data
                break

        if round_num is None or not sq_results:
            return {"results": [], "race_info": None, "season": season, "round": None}

        race_info = next((r for r in schedule if r.get("round") == round_num), None)
    fav_drivers, fav_teams = await _classification_favorites(user_id)
    results = []
    for r in sq_results:
        pos = r.get("position", 0)
        driver_code = r.get("driver", "")
        results.append({
            "position": pos,
            "driver": driver_code,
            **({"team": r["team"]} if r.get("team") else {}),
            "name": r.get("name", ""),
            "best": r.get("best", "-"),
            "segment": _segment_by_position(pos),
            "is_favorite_driver": str(driver_code).upper() in fav_drivers,
            "is_favorite_team": any(_team_matches(team, r.get("team")) for team in fav_teams),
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
    data = await _public_weekend(season, round_number, details=True)
    if not data:
        raise HTTPException(status_code=404, detail="Race not found")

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


_comparison_loads = SingleFlight()


async def _comparison_rounds(season: int, *, include_qualifying: bool):
    return await _comparison_loads.run(
        f"{season}:{include_qualifying}",
        lambda: _load_comparison_rounds(season, include_qualifying=include_qualifying),
    )


async def _load_comparison_rounds(season: int, *, include_qualifying: bool):
    """Check race availability first. Schedule only the qualifying rounds we can use."""
    schedule = await public_stats.schedule_for_display(season, get_season_schedule_short_async) or []
    if not schedule:
        return {"error": f"Нет расписания на {season} год"}
    schedule = [r for r in schedule if not r.get("is_cancelled") and not r.get("is_testing") and r.get("round")]
    now = datetime.now(timezone.utc)
    passed = _get_passed_races(schedule, now)
    preloaded = {}
    latest = next((r for r in reversed(schedule) if (start := parse_utc_iso(r.get("race_start_utc"))) and start <= now), None)
    numbers = [r["round"] for r in passed]
    if latest and latest not in passed:
        numbers.append(latest["round"])
    published = await public_stats.read_rounds(season, numbers, include_qualifying)
    has_races = any(kind == "race" for _, kind in published)
    if any((n, "race") not in published or (include_qualifying and (n, "quali") not in published)
           for n in numbers):
        await public_stats.request_season(season)
    if latest and latest not in passed:
        # A published result can arrive during the post-start buffer.
        frame = published.get((latest["round"], "race"))
        if not has_races:
            try:
                frame = await get_race_results_async(season, latest["round"])
            except Exception:
                frame = None
        if points_confirmed(frame):
            passed.append(latest)
            preloaded[latest["round"]] = frame
    if not passed:
        return {"error": f"В {season} году ещё не было прошедших гонок для сравнения."}

    slots = asyncio.Semaphore(3)

    async def load(round_num, *, qualifying=False):
        if not qualifying and round_num in preloaded:
            return preloaded[round_num]
        cached = published.get((round_num, "quali" if qualifying else "race"))
        # A hole in an otherwise prepared series is a missing sample, never
        # a reason to block every other race on a provider retry.
        if cached is not None or has_races:
            return cached
        async with slots:
            if qualifying:
                return await get_quali_for_round_async(season, round_num, limit=100)
            return await get_race_results_async(season, round_num)

    races = await asyncio.gather(*(load(r["round"]) for r in passed), return_exceptions=True)
    ready = {r["round"]: frame for r, frame in zip(passed, races) if points_confirmed(frame)}
    qualifying_results = {}
    if include_qualifying:
        rounds = [r["round"] for r in passed if r["round"] in ready and r.get("qualifying_status") != "cancelled"]
        payloads = await asyncio.gather(*(load(rn, qualifying=True) for rn in rounds), return_exceptions=True)
        for rn, payload in zip(rounds, payloads):
            if isinstance(payload, tuple) and len(payload) == 2 and payload[0] == rn:
                payload = payload[1]
            if isinstance(payload, list):
                qualifying_results[rn] = confirmed_positions(
                    (row.get("position"), row.get("driver")) for row in payload if isinstance(row, dict)
                )
    return {
        "labels": [(r.get("event_name") or f"Этап {r['round']}").replace(" Grand Prix", "").replace("Gp", "")
                   for r in passed],
        "races": [ready.get(r["round"]) for r in passed],
        "qualifying": qualifying_results,
    }


def _comparison_series(data, codes, totals, histories):
    race_wins = dict.fromkeys(codes, 0)
    quali_wins = dict.fromkeys(codes, 0)
    quali_samples = 0
    for points in zip(*histories.values()):
        if None not in points and max(points) > 0:
            best = max(points)
            for code, value in zip(histories, points):
                if value == best:
                    race_wins[code] += 1
    for positions in data["qualifying"].values():
        if all(code in positions.values() for code in codes):
            quali_samples += 1
            best_position = min(place for place, code in positions.items() if code in histories)
            quali_wins[positions[best_position]] += 1

    series = []
    for code in codes:
        scores = [points for points in histories[code] if points is not None]
        series.append({
            "code": code,
            "history": histories[code],
            "race_wins": race_wins[code],
            "race_samples": len(scores),
            "quali_wins": quali_wins[code],
            "quali_samples": quali_samples,
            "total_points": totals[code],
            "average_points": round(sum(scores) / len(scores), 3) if scores else None,
        })
    return {
        "labels": data["labels"], "series": series,
        "data_incomplete": any(None in values for values in histories.values()),
    }


async def _build_driver_comparison(driver_codes: list[str], season: int):
    data = await _comparison_rounds(season, include_qualifying=True)
    if "error" in data:
        return data
    # Official totals include sprints and retrospective championship adjustments.
    standings = await _public_standings("drivers", season)
    if standings is None or standings.empty or standings.attrs.get("preseason"):
        return {"error": "Официальный зачёт недоступен. Попробуйте обновить сравнение позже."}
    totals = {
        str(row.get("driverCode", "")).upper(): finite_number(row.get("points"))
        for _, row in standings.iterrows()
    }
    if any(totals.get(code) is None for code in driver_codes):
        return {"error": "Не для всех выбранных пилотов доступны очки официального зачёта."}
    histories = {code: [] for code in driver_codes}
    for frame in data["races"]:
        points = {}
        if frame is not None and "Abbreviation" in frame:
            scores = frame["Points" if "Points" in frame else "points"]
            for name, value in zip(frame["Abbreviation"], scores):
                code = _result_text(name).upper()
                points[code] = None if code in points else finite_number(value)
        for code in histories:
            histories[code].append(points.get(code))
    return _comparison_series(data, driver_codes, totals, histories)


@web_app.get("/api/compare/multi")
async def api_compare_multi(
    drivers: str = Query(..., min_length=1),
    season: int | None = Query(None, ge=1950, le=2100),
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
    return await _build_driver_comparison(driver_codes, season or datetime.now(timezone.utc).year)


@web_app.get("/api/compare")
async def api_compare(d1: str, d2: str, season: int | None = None):
    """Backward-compatible pair comparison for existing clients."""
    season = season or datetime.now(timezone.utc).year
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


# Exact, case-insensitive aliases. "RB" must never match "Red Bull ... RBPT".
TEAM_NAME_ALIASES = {
    RED_BULL_NAME: (*RED_BULL_ALIASES, "red_bull", "Red Bull Racing Honda", "Red Bull Racing RBPT"),
    "RB F1 Team": ("Racing Bulls", "Visa Cash App RB", "Racing Bulls Honda RBPT", "RB",
                    "Visa Cash App Racing Bulls", "RB Honda RBPT", "Racing Bulls Ford"),
    "Alpine F1 Team": ("Alpine", "Alpine Renault", "Alpine Mercedes"),
    "Sauber": ("Stake F1 Team Kick Sauber", "Kick Sauber", "Alfa Romeo Sauber", "Stake F1 Team"),
    "Haas F1 Team": ("Haas", "Haas Ferrari", "MoneyGram Haas F1 Team"),
    "McLaren": ("McLaren Mercedes",),
    "Williams": ("Williams Mercedes",),
    "Aston Martin": ("Aston Martin Mercedes", "Aston Martin Honda", "aston_martin"),
    "Cadillac": ("Cadillac Ferrari", "Cadillac F1 Team"),
}


def _team_key(value) -> str:
    return " ".join(unicodedata.normalize("NFKC", _result_text(value)).casefold().split())


_TEAM_ALIASES = {
    _team_key(value): _team_key(name)
    for name, aliases in TEAM_NAME_ALIASES.items() for value in aliases
}


def _team_identity(value) -> str:
    key = _team_key(value)
    return _TEAM_ALIASES.get(key, key)


def _team_matches(selected: str, row_value: str) -> bool:
    selected_key = _team_identity(selected)
    return bool(selected_key and selected_key == _team_identity(row_value))


def _team_points_for_comparison(df: pd.DataFrame, team_name: str, constructor_id: str = "") -> float | None:
    if not points_confirmed(df):
        return None
    values = []
    for row in df.itertuples(index=False):
        race_id = _team_key(getattr(row, "constructorId", None)) or _team_key(getattr(row, "ConstructorId", None))
        name = getattr(row, "TeamName", getattr(row, "Constructor", None))
        # Prefer the same season's constructor identifier when both feeds carry it.
        if constructor_id and race_id:
            matches = constructor_id == race_id
        else:
            matches = _team_matches(team_name, name) or _team_matches(constructor_id, name)
        if matches:
            values.append(float(getattr(row, "Points", getattr(row, "points", None))))
    return sum(values) if values else None


async def _build_team_comparison(team_names: list[str], season: int):
    data = await _comparison_rounds(season, include_qualifying=False)
    if "error" in data:
        return data
    standings = await _public_standings("constructors", season)
    if standings is None or standings.empty or standings.attrs.get("preseason"):
        return {"error": "Официальный зачёт команд недоступен. Попробуйте позже."}
    totals, histories = {}, {}
    for name in team_names:
        matches = [row for _, row in standings.iterrows()
                   if _team_matches(name, row.get("constructorName")) or _team_matches(name, row.get("constructorId"))]
        if len(matches) != 1 or (points := finite_number(matches[0].get("points"))) is None:
            return {"error": "Не для всех выбранных команд доступны очки официального зачёта."}
        totals[name] = points
        constructor_id = _team_key(matches[0].get("constructorId"))
        histories[name] = [_team_points_for_comparison(frame, matches[0].get("constructorName"), constructor_id)
                           for frame in data["races"]]
    return _comparison_series(data, team_names, totals, histories)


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
                headers = {"Cache-Control": "no-cache"} if path.suffix == ".html" else None
                return FileResponse(str(path), headers=headers)
        except (ValueError, RuntimeError, OSError):
            raise HTTPException(404, "Page not found") from None
    raise HTTPException(404, "Page not found")
