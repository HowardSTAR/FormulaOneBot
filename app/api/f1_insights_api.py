from datetime import datetime, timezone
import re

from aiohttp import ClientResponseError
from fastapi import APIRouter, HTTPException, Query, Response
from typing import Literal
from app.services.driver_guides import get_driver_guide
from app.services.race_recap import get_race_recap_with_news as get_race_recap
from app.services.standings_history import get_standings_history
from app.services.pirelli_motorsport import get_profile

router = APIRouter(prefix="/api", tags=["F1 insights"])


@router.get('/circuit-profile')
async def circuit_profile(response: Response, season: int = Query(ge=1950, le=2100), round: int = Query(ge=1, le=30)):
    response.headers['Cache-Control'] = 'public, max-age=300'
    try:
        return await get_profile(season, round)
    except RuntimeError as exc:
        raise HTTPException(503, 'Профиль трассы временно недоступен') from exc


@router.get("/standings-history")
async def standings_history(kind: Literal["drivers", "constructors"], ids: str,
                            start_year: int = Query(ge=1950), end_year: int = Query(ge=1950)):
    identifiers = list(dict.fromkeys(ids.split(",")))
    minimum = 1950 if kind == "drivers" else 1958
    if (not 1 <= len(identifiers) <= 3 or any(not re.fullmatch(r"[a-z0-9_-]{1,60}", identifier) for identifier in identifiers)
            or not minimum <= start_year <= end_year <= datetime.now(timezone.utc).year
            or end_year - start_year > 9):
        raise HTTPException(422, "Выберите до трёх участников и диапазон до 10 сезонов. Личный зачёт — с 1950, Кубок конструкторов — с 1958.")
    return await get_standings_history(kind, identifiers, start_year, end_year)


@router.get("/driver-guide")
async def driver_guide(driverId: str = Query(pattern=r"^[a-z0-9_-]{1,60}$")):
    return {"guide": get_driver_guide(driverId)}


@router.get("/race-recap")
async def race_recap(response: Response, season: int = Query(ge=1950), round_num: int = Query(ge=1, le=30)):
    if season > datetime.now(timezone.utc).year:
        raise HTTPException(422, "Сезон ещё не начался")
    response.headers["Cache-Control"] = "no-store"
    return await get_race_recap(season, round_num)


@router.get("/driver-season")
async def compare_driver_season(season: int = Query(ge=1950), driverId: str = Query(pattern=r"^[a-z0-9_-]{1,60}$")):
    from app.services.standings_history import driver_season
    if season > datetime.now(timezone.utc).year:
        raise HTTPException(422, "Сезон ещё не начался")
    try:
        return await driver_season(season, driverId)
    except Exception as exc:
        status = 429 if isinstance(exc, ClientResponseError) and exc.status == 429 else 503
        raise HTTPException(status, "Результаты пилота временно недоступны") from exc


@router.get("/driver-champions")
async def driver_championships():
    from app.services.standings_history import driver_champions
    return {"champions": await driver_champions()}
