"""Game attempts, shared leaderboard profiles, scores and public replays."""
import hashlib
import json
import math
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, model_validator, field_validator

from app.api.auth_api import (
    get_optional_hybrid_telegram_id as get_optional_user_id,
    require_hybrid_telegram_id as get_current_user_id,
)
from app.services import game_seasons
from app.race_rules import SUPPORTED_TRACK_IDS, validate_race_path
from app.db import (
    db,
    get_reaction_profile, upsert_reaction_profile,
    start_game_attempt, save_reaction_score, get_reaction_leaderboard,
    save_race_game_score, get_race_game_leaderboard, get_race_game_ghost,
    save_reflex_grid_score, get_reflex_grid_leaderboard,
)

router = APIRouter()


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


@router.get("/api/reaction-leaderboard/profile")
async def api_game_leaderboard_profile(
    user_id: int = Depends(get_current_user_id),
):
    """Общее имя и настройка участия для обеих мини-игр."""
    return await get_reaction_profile(user_id)


@router.post("/api/reaction-leaderboard/profile")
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


def _season(season: int | None = Query(None, ge=game_seasons.FIRST_SEASON)):
    if season is not None and season > game_seasons.current_season():
        raise HTTPException(422, "Unavailable game season")
    return season


@router.get("/api/reaction-leaderboard")
async def api_reaction_leaderboard(
    user_id: Optional[int] = Depends(get_optional_user_id),
    season: int | None = Depends(_season),
):
    return await get_reaction_leaderboard(user_id, season=season)


@router.post("/api/game-attempts")
async def api_start_attempt(body: GameAttempt, user_id: int = Depends(get_current_user_id)):
    return {"attempt": await start_game_attempt(user_id, body.variant)}


@router.post("/api/reaction-leaderboard/score")
async def api_reaction_leaderboard_score(
    body: ReactionScoreRequest,
    user_id: int = Depends(get_current_user_id),
):
    saved = await save_reaction_score(user_id, body.time_ms, body.attempt)
    return {"status": "ok", "saved": saved}


@router.get("/api/race-game-leaderboard")
async def api_race_game_leaderboard(
    response: Response,
    track_id: str = Query("emerald-loop-v1"),
    user_id: Optional[int] = Depends(get_optional_user_id),
    season: int | None = Depends(_season),
):
    response.headers["Cache-Control"] = "no-store"
    if track_id not in SUPPORTED_TRACK_IDS:
        raise HTTPException(422, "Unsupported track_id")
    return await get_race_game_leaderboard(user_id, track_id=track_id, season=season)


@router.get("/api/race-game/ghost")
async def api_public_race_game_ghost(
    request: Request,
    track_id: str = Query("emerald-loop-v1"),
    season: int | None = Depends(_season),
):
    """Public replay, independent of the viewer's account or session."""
    if track_id not in SUPPORTED_TRACK_IDS:
        raise HTTPException(422, "Unsupported track_id")
    data = {"track_id": track_id, "ghost": await get_race_game_ghost(track_id, season=season)}
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    tag = '"' + hashlib.sha256(body).hexdigest() + '"'
    headers = {"ETag": tag, "Cache-Control": "public, no-cache"}
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@router.post("/api/race-game-leaderboard/score")
async def api_race_game_leaderboard_score(
    body: RaceGameScoreRequest,
    user_id: int = Depends(get_current_user_id),
):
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
    reason = message = None
    if not saved:
        if (await get_reaction_profile(user_id))["participate"]:
            reason = "invalid_score"
            message = "Результат не прошёл проверку и не был сохранён."
        else:
            reason = "leaderboard_opted_out"
            message = "Участие в общей таблице отключено. Включите его в настройках игрового профиля."
    return {
        "status": "ok",
        "saved": saved,
        "leaderboard": leaderboard,
        "auto_enrolled": False,
        "reason": reason,
        "message": message,
        "challenge": challenge_result,
    }


@router.get("/api/reflex-grid-leaderboard")
async def api_reflex_grid_leaderboard(
    mode: str = Query(...),
    difficulty: str = Query(...),
    user_id: Optional[int] = Depends(get_optional_user_id),
    season: int | None = Depends(_season),
):
    try:
        return await get_reflex_grid_leaderboard(mode, difficulty, user_id, season=season)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/reflex-grid-leaderboard/score")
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
