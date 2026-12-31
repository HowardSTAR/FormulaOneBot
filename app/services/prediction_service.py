import re
import os
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

from app.db import db
from app.services.published_calendar import latest_year
from app.services.classification import confirmed_positions, qualifying_order_confirmed
from app.f1_data import get_driver_standings_async, get_season_schedule_short_async


PREDICTION_CLOSING_LEAD = timedelta(hours=2)
SPRINT_FIELDS = (
    "sprint_pole_driver",
    "sprint_winner_driver",
)
PREDICTION_FIELDS = SPRINT_FIELDS + (
    "pole_driver",
    "winner_driver",
    "second_driver",
    "third_driver",
    "fourth_driver",
    "fifth_driver",
    "fastest_lap_driver",
    "first_retirement_driver",
    "safety_car",
)
DRIVER_FIELDS = PREDICTION_FIELDS[:-1]
PLACEMENT_FIELDS = (
    "winner_driver",
    "second_driver",
    "third_driver",
    "fourth_driver",
    "fifth_driver",
)
PLACEMENT_TARGETS = {
    "winner_driver": 1,
    "second_driver": 2,
    "third_driver": 3,
    "fourth_driver": 4,
    "fifth_driver": 5,
}
EXACT_POINTS = {
    "sprint_pole_driver": 3,
    "sprint_winner_driver": 3,
    "pole_driver": 3,
    "winner_driver": 8,
    "second_driver": 5,
    "third_driver": 5,
    "fourth_driver": 5,
    "fifth_driver": 5,
    "fastest_lap_driver": 2,
    "first_retirement_driver": 2,
    "safety_car": 2,
}
PREDICTION_SCORING_RULES = [
    {"key": "sprint_pole_driver", "label": "Спринт-поул", "exact": 3, "offsets": [0, 0, 0]},
    {"key": "sprint_winner_driver", "label": "Спринт-победа", "exact": 3, "offsets": [0, 0, 0]},
    {"key": "pole_driver", "label": "Поул-позиция", "exact": 3, "offsets": [0, 0, 0]},
    {"key": "winner_driver", "label": "Победитель", "exact": 8, "offsets": [3, 2, 1]},
    {"key": "second_driver", "label": "2 место", "exact": 5, "offsets": [3, 2, 1]},
    {"key": "third_driver", "label": "3 место", "exact": 5, "offsets": [3, 2, 1]},
    {"key": "fourth_driver", "label": "4 место", "exact": 5, "offsets": [3, 2, 1]},
    {"key": "fifth_driver", "label": "5 место", "exact": 5, "offsets": [3, 2, 1]},
    {"key": "fastest_lap_driver", "label": "Лучший круг", "exact": 2, "offsets": [0, 0, 0]},
    {"key": "first_retirement_driver", "label": "Сход №1", "exact": 2, "offsets": [0, 0, 0]},
    {"key": "safety_car", "label": "Машина безопасности", "exact": 2, "offsets": [0, 0, 0]},
]
EVENT_SHORT_CODES = {
    "australian": "AUS",
    "chinese": "CHN",
    "japanese": "JPN",
    "bahrain": "BHR",
    "saudi": "SAU",
    "miami": "MIA",
    "emilia": "EMI",
    "monaco": "MON",
    "spanish": "ESP",
    "barcelona": "ESP",
    "canadian": "CAN",
    "austrian": "AUT",
    "british": "GBR",
    "belgian": "BEL",
    "hungarian": "HUN",
    "dutch": "NED",
    "italian": "ITA",
    "azerbaijan": "AZE",
    "singapore": "SGP",
    "united states": "USA",
    "mexico": "MEX",
    "são paulo": "BRA",
    "sao paulo": "BRA",
    "las vegas": "LV",
    "qatar": "QAT",
    "abu dhabi": "ABU",
}


def event_short_code(event_name: str | None, round_num: int) -> str:
    normalized = str(event_name or "").strip().lower()
    for marker, code in EVENT_SHORT_CODES.items():
        if marker in normalized:
            return code
    words = [
        word
        for word in re.findall(r"[A-Za-zА-Яа-яЁё]+", str(event_name or ""))
        if word.lower() not in {"grand", "prix", "гран", "при"}
    ]
    if len(words) == 1:
        return words[0][:3].upper()
    return "".join(word[0] for word in words[:3]).upper() or f"R{round_num}"


def normalize_driver_code(value: Any) -> str:
    code = str(value or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{2,4}", code):
        raise ValueError("Некорректный код пилота")
    return code


def parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def race_day_prediction_exception(event: dict[str, Any]) -> bool:
    """A dated, stage-scoped operator exception; it cannot affect later races."""
    race = parse_utc(event.get('race_start_utc'))
    if race is None:
        return False
    spec = os.getenv('PREDICTION_RACE_DAY_EXCEPTION', '').strip()
    until_raw = os.getenv('PREDICTION_RACE_DAY_EXCEPTION_UNTIL', '').strip()
    until = parse_utc(until_raw)
    return (spec == f"{race.year}:{event.get('round')}:{race.date().isoformat()}"
            and (not until_raw or bool(until and until.date() == race.date())))


class PredictionWindowClosed(ValueError):
    pass


def expected_result_fields(event):
    fields = {
        "winner_driver", "second_driver", "third_driver", "fourth_driver", "fifth_driver",
        "fastest_lap_driver", "first_retirement_driver", "safety_car",
    }
    if event.get("qualifying_status") != "cancelled":
        fields.add("pole_driver")
    if event.get("sprint_quali_start_utc") and event.get("sprint_qualifying_status") != "cancelled":
        fields.add("sprint_pole_driver")
    if event.get("sprint_start_utc") and event.get("sprint_status") != "cancelled":
        fields.add("sprint_winner_driver")
    return fields


def get_prediction_window(event: dict[str, Any]) -> tuple[datetime | None, datetime | None]:
    """Return the single UTC source of truth for prediction open/cutoff times."""
    opens_at = parse_utc(
        event.get("practice1_start_utc")
        or event.get("first_session_start_utc")
    )
    deadline = parse_utc(event.get("quali_start_utc"))
    if event.get("qualifying_status") in {"cancelled", "canceled", "postponed", "delayed"}:
        return opens_at, None
    if race_day_prediction_exception(event):
        deadline = parse_utc(event.get('race_start_utc'))
        until = parse_utc(os.getenv('PREDICTION_RACE_DAY_EXCEPTION_UNTIL'))
        if until and deadline:
            deadline = min(until, deadline)
    if opens_at and deadline and deadline <= opens_at:
        return None, None
    return opens_at, deadline


def sprint_prediction_deadline(event):
    """Sprint picks lock at SQ. The GP form must still be accepting predictions."""
    opens, closes = get_prediction_window(event)
    sprint = parse_utc(event.get("sprint_quali_start_utc"))
    if (event.get("is_cancelled") or event.get("is_postponed")
            or event.get("sprint_qualifying_status") in {"cancelled", "canceled", "postponed", "delayed", "abandoned"}
            or event.get("sprint_status") in {"cancelled", "canceled", "abandoned"}):
        return None
    return sprint if opens and sprint and closes and opens < sprint < closes else None


async def get_prediction_context(now_utc: datetime | None = None) -> dict[str, Any]:
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    season = now.year
    candidates = []
    for season in range(now.year, latest_year(now.year) + 1):
        for event in await get_season_schedule_short_async(season) or []:
            if event.get("is_cancelled") or event.get("is_testing"):
                continue
            race_at = parse_utc(event.get("race_start_utc"))
            if race_at and now <= race_at + timedelta(hours=6):
                candidates.append((race_at, event))
        if candidates:
            break
    if not candidates:
        return {
            "status": "unavailable",
            "season": season,
            "round": None,
            "has_sprint": False,
            "is_open": False,
        }

    _, event = min(candidates, key=lambda item: item[0])
    has_sprint = bool(event.get("sprint_start_utc") or event.get("sprint_quali_start_utc"))
    opens_at, deadline = get_prediction_window(event)
    return {
        "status": "ok",
        "season": season,
        "round": int(event["round"]),
        "event_name": event.get("event_name") or "Гран-при",
        "opens_at_utc": opens_at.isoformat() if opens_at else None,
        "deadline_utc": deadline.isoformat() if deadline else None,
        "race_start_utc": event.get("race_start_utc"),
        "has_sprint": has_sprint,
        "sprint_deadline_utc": event.get("sprint_quali_start_utc") if sprint_prediction_deadline(event) else None,
        "pole_closed": event.get("qualifying_status") in {"live", "finished", "completed", "abandoned"},
        "bets_closed": bool(event.get("is_postponed") or event.get("race_status") in
                            {"cancelled", "canceled", "abandoned", "live", "finished", "completed"}),
        "is_open": bool(opens_at and deadline and opens_at <= now < deadline),
        "race_day_exception": race_day_prediction_exception(event),
        "server_now_utc": now.isoformat(),
    }


async def get_prediction_drivers(season: int) -> list[dict[str, str]]:
    standings = await get_driver_standings_async(season)
    if standings is None or standings.empty:
        return []
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for _, row in standings.iterrows():
        code = str(row.get("driverCode") or row.get("Abbreviation") or "").strip().upper()
        if not code or code in seen:
            continue
        given = str(row.get("givenName") or row.get("FirstName") or "").strip()
        family = str(row.get("familyName") or row.get("LastName") or "").strip()
        name = f"{given} {family}".strip() or code
        seen.add(code)
        result.append({"code": code, "name": name,
                       "constructorName": str(row.get("constructorName") or row.get("TeamName") or "")})
    return result


async def get_prediction_profile(user_id: int) -> dict[str, Any]:
    if not db.conn:
        await db.connect()
    async with db.conn.execute(
        "SELECT display_name FROM prediction_profiles WHERE user_id = ?",
        (int(user_id),),
    ) as cursor:
        row = await cursor.fetchone()
    return {"display_name": str(row["display_name"]) if row else "", "completed": bool(row)}


async def save_prediction_profile(user_id: int, display_name: str) -> dict[str, Any]:
    if not db.conn:
        await db.connect()
    async with db.transaction() as conn:
        name = await write_prediction_name(conn,user_id,display_name)
    return {"display_name": name, "completed": True}


async def write_prediction_name(conn,user_id,display_name):
    name = " ".join(str(display_name or "").split())
    if not 2 <= len(name) <= 40:
        raise ValueError("Имя участника должно содержать от 2 до 40 символов")
    await conn.execute(
        """
        INSERT INTO prediction_profiles(user_id, display_name)
        VALUES(?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            display_name = excluded.display_name,
            updated_at = CURRENT_TIMESTAMP
        """,
        (int(user_id), name),
    )
    return name


async def get_user_prediction(user_id: int, season: int, round_num: int) -> dict[str, Any] | None:
    if not db.conn:
        await db.connect()
    async with db.conn.execute(
        """
        SELECT rp.* FROM race_predictions rp
        WHERE rp.user_id = ? AND rp.season = ? AND rp.round = ?
        """,
        (int(user_id), int(season), int(round_num)),
    ) as cursor:
        row = await cursor.fetchone()
    return dict(row) if row else None


async def save_user_prediction(
    user_id: int,
    season: int,
    round_num: int,
    payload: dict[str, Any],
    allowed_driver_codes: set[str] | None = None,
    require_sprint: bool = False,
    championship_context: dict | None = None,
    deadline_utc: str | None = None,
    sprint_deadline_utc: str | None = None,
    betting_context: dict | None = None,
) -> dict[str, Any]:
    profile = await get_prediction_profile(user_id)
    if not profile["completed"]:
        raise ValueError("Сначала укажите имя участника")

    normalized: dict[str, Any] = {}
    for field in DRIVER_FIELDS:
        if field in SPRINT_FIELDS:
            continue
        normalized[field] = normalize_driver_code(payload.get(field))
        if allowed_driver_codes is not None and normalized[field] not in allowed_driver_codes:
            raise ValueError(f"Пилот {normalized[field]} отсутствует в текущем сезоне")
    if len({normalized[field] for field in PLACEMENT_FIELDS}) != len(PLACEMENT_FIELDS):
        raise ValueError("Пилоты в первой пятёрке не должны повторяться")

    safety_car = payload.get("safety_car")
    if not isinstance(safety_car, bool):
        raise ValueError("Для машины безопасности выберите Да или Нет")
    normalized["safety_car"] = int(safety_car)
    title_answers = None
    if championship_context is not None:
        from app.services.championship import normalize_answers
        if championship_context.get('status') == 'unavailable' and payload.get('championship'):
            raise ValueError('Условия титула временно недоступны. Обновите прогноз')
        title_answers = normalize_answers(payload.get('championship'), championship_context)

    async with db.transaction() as conn:
        now = datetime.now(timezone.utc)
        cutoff = parse_utc(deadline_utc)
        if cutoff and now >= cutoff:
            raise PredictionWindowClosed('Приём прогнозов закрыт: срок приёма истёк')
        sprint_cutoff = parse_utc(sprint_deadline_utc)
        if require_sprint and sprint_cutoff and now < sprint_cutoff:
            for field in SPRINT_FIELDS:
                code = normalize_driver_code(payload.get(field))
                if allowed_driver_codes is not None and code not in allowed_driver_codes:
                    raise ValueError(f"Пилот {code} отсутствует в текущем сезоне")
                normalized[field] = code
        else:
            # Late GP submissions cannot add or replace an already known sprint result.
            saved = await (await conn.execute(
                "SELECT sprint_pole_driver, sprint_winner_driver FROM race_predictions "
                "WHERE user_id=? AND season=? AND round=?", (user_id, season, round_num)
            )).fetchone() if require_sprint else None
            for field in SPRINT_FIELDS:
                normalized[field] = saved[field] if saved else None
        from app.services.prediction_bets import place, write_draft
        await write_draft(conn, user_id, (season, round_num), payload.get("draft_version"))
        values = [normalized[field] for field in PREDICTION_FIELDS]
        old_values = ", ".join("race_predictions." + k for k in PREDICTION_FIELDS)
        new_values = ", ".join("excluded." + k for k in PREDICTION_FIELDS)
        await conn.execute(
            f"""
            INSERT INTO race_predictions(
                user_id, season, round, sprint_pole_driver, sprint_winner_driver,
                pole_driver, winner_driver, second_driver,
                third_driver, fourth_driver, fifth_driver, fastest_lap_driver,
                first_retirement_driver, safety_car
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, season, round) DO UPDATE SET
                sprint_pole_driver=excluded.sprint_pole_driver,
                sprint_winner_driver=excluded.sprint_winner_driver,
                pole_driver=excluded.pole_driver,
                winner_driver=excluded.winner_driver,
                second_driver=excluded.second_driver,
                third_driver=excluded.third_driver,
                fourth_driver=excluded.fourth_driver,
                fifth_driver=excluded.fifth_driver,
                fastest_lap_driver=excluded.fastest_lap_driver,
                first_retirement_driver=excluded.first_retirement_driver,
                safety_car=excluded.safety_car,
                updated_at=CURRENT_TIMESTAMP
            WHERE ({old_values}) IS DISTINCT FROM ({new_values})
            """,
            (user_id, int(season), int(round_num), *values),
        )
        if title_answers is not None:
            title_snapshot = {k: v for k, v in championship_context.items() if k not in {'drivers', 'constructors'}}
            for kind in ('drivers', 'constructors'):
                title_snapshot[kind] = [{k: v for k, v in c.items() if k != 'scenarios'} for c in championship_context.get(kind, [])]
            await conn.execute(
                'UPDATE race_predictions SET championship_json=?, championship_context_json=? '
                'WHERE user_id=? AND season=? AND round=?',
                (json.dumps(title_answers, ensure_ascii=False), json.dumps(title_snapshot, ensure_ascii=False),
                 user_id, int(season), int(round_num)))
        await place(conn, user_id, (season, round_num), normalized, payload.get("bets"),
                    betting_context, payload.get("bet_version"))
        from app.services.coins import submitted
        await submitted(conn,user_id,season,round_num,values,require_sprint,title_answers)
    from app.services.engagement import activate_saved
    await activate_saved(user_id, 'prediction', int(season), int(round_num), database=db)
    return {**normalized, 'championship': title_answers}


def _row_code(row: pd.Series) -> str | None:
    for key in ("Abbreviation", "DriverCode", "driverCode"):
        value = row.get(key)
        if value is not None and not pd.isna(value):
            code = str(value).strip().upper()
            if code and code != "?":
                return code
    return None


def build_actual_answers(
    race_results: pd.DataFrame,
    qualifying_results: list[dict[str, Any]],
    sprint_qualifying_results: list[dict[str, Any]] | None = None,
    sprint_results: pd.DataFrame | None = None,
    extra_facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Строит только подтверждённые API факты; отсутствующие категории остаются None."""
    answers: dict[str, Any] = {field: None for field in PREDICTION_FIELDS}

    def pole(rows):
        if not qualifying_order_confirmed(rows):
            return None
        return confirmed_positions(
            (row.get("position"), row.get("driver")) for row in rows
        ).get(1)

    def places(frame):
        if frame is None or frame.empty or "Position" not in frame:
            return {}
        if "DataComplete" in frame and not frame["DataComplete"].eq(True).fillna(False).all():
            return {}
        return confirmed_positions((row["Position"], _row_code(row)) for _, row in frame.iterrows())

    answers["sprint_pole_driver"] = pole(sprint_qualifying_results)
    answers["sprint_winner_driver"] = places(sprint_results).get(1)
    answers["pole_driver"] = pole(qualifying_results)
    positions = places(race_results)
    if all(place in positions for place in PLACEMENT_TARGETS.values()):
        answers["_race_positions"] = {code: place for place, code in positions.items()}
        for field, place in PLACEMENT_TARGETS.items():
            answers[field] = positions[place]

    if race_results is not None and not race_results.empty and "Position" in race_results.columns:
        ordered = race_results.copy()
        ordered["_position"] = pd.to_numeric(ordered["Position"], errors="coerce")
        ordered = ordered.dropna(subset=["_position"]).sort_values("_position")
        fastest_row = None
        if "FastestLapRank" in ordered.columns:
            rank = pd.to_numeric(ordered["FastestLapRank"], errors="coerce")
            matches = ordered[rank == 1]
            if not matches.empty:
                fastest_row = matches.iloc[0]
        elif "FastestLapTime" in ordered.columns:
            lap_times = pd.to_timedelta(ordered["FastestLapTime"], errors="coerce")
            if lap_times.notna().any():
                fastest_row = ordered.loc[lap_times.idxmin()]
        if fastest_row is not None:
            answers["fastest_lap_driver"] = _row_code(fastest_row)

        status_column = "Status" if "Status" in ordered.columns else None
        laps_column = next((name for name in ("Laps", "NumberOfLaps") if name in ordered.columns), None)
        if status_column and laps_column:
            retired = ordered[
                ~ordered[status_column].astype(str).str.match(r"^(Finished|\+\d+ Lap)", case=False, na=False)
            ].copy()
            retired["_laps"] = pd.to_numeric(retired[laps_column], errors="coerce")
            retired = retired.dropna(subset=["_laps"]).sort_values("_laps")
            if not retired.empty:
                answers["first_retirement_driver"] = _row_code(retired.iloc[0])

    return apply_race_facts(answers, extra_facts)


def apply_race_facts(answers: dict[str, Any], extra_facts: dict[str, Any] | None) -> dict[str, Any]:
    """Supplement a classification only with facts unrelated to finishing positions."""
    for key, value in (extra_facts or {}).items():
        if key in {"fastest_lap_driver", "first_retirement_driver", "safety_car"} and value is not None:
            answers[key] = normalize_driver_code(value) if key != "safety_car" else int(bool(value))
    if extra_facts is not None:
        # Do not retain the classification-based guess when chronology is unknown.
        answers["first_retirement_driver"] = extra_facts.get("first_retirement_driver")
        answers["_first_retirement_drivers"] = extra_facts.get("first_retirement_drivers") or (
            [answers["first_retirement_driver"]] if answers["first_retirement_driver"] else []
        )
        answers["_race_facts"] = extra_facts
    return answers


def first_retirement_winners(answers: dict[str, Any]) -> set[str]:
    winners = answers.get("_first_retirement_drivers") or answers.get("first_retirement_drivers")
    if winners is None:
        facts = answers.get("race_facts_json") or answers.get("_race_facts") or {}
        if isinstance(facts, str):
            try:
                facts = json.loads(facts) or {}
            except (TypeError, ValueError):
                facts = {}
        winners = facts.get("first_retirement_drivers") if isinstance(facts, dict) else None
    if not winners:
        winners = [answers["first_retirement_driver"]] if answers.get("first_retirement_driver") else []
    if isinstance(winners, str):
        winners = [winners]
    return {str(code).upper() for code in winners if code}


def calculate_prediction_points(prediction: Any, answers: dict[str, Any]) -> int:
    """Начисляет баллы по матрице сезона-2026 из правил прогнозов."""
    race_positions = dict(answers.get("_race_positions") or {})
    if not race_positions:
        race_positions = {
            str(answers[field]): target
            for field, target in PLACEMENT_TARGETS.items()
            if answers.get(field)
        }

    points = 0
    for field in PREDICTION_FIELDS:
        actual = answers.get(field)
        if actual is None:
            continue
        predicted = prediction[field]
        if field in PLACEMENT_TARGETS:
            actual_position = race_positions.get(str(predicted))
            if actual_position is None:
                continue
            delta = abs(actual_position - PLACEMENT_TARGETS[field])
            if delta == 0:
                points += EXACT_POINTS[field]
            elif delta == 1:
                points += 3
            elif delta == 2:
                points += 2
            elif delta == 3:
                points += 1
        elif field == "first_retirement_driver" and str(predicted).upper() in first_retirement_winners(answers):
            points += EXACT_POINTS[field]
        elif predicted == actual:
            points += EXACT_POINTS[field]
    return points


def prediction_breakdown(prediction, answers, *, historical=False):
    facts = answers.get("race_facts_json") or answers.get("_race_facts") or {}
    if isinstance(facts, str):
        facts = json.loads(facts) or {}
    if not isinstance(facts, dict):
        facts = {}
    positions = answers.get("_race_positions") or facts.get("race_positions") or {
        str(answers[f]): pos for f, pos in PLACEMENT_TARGETS.items() if answers.get(f)
    }
    items = []
    for rule in PREDICTION_SCORING_RULES:
        field = rule["key"]
        predicted, actual = prediction[field], answers.get(field)
        if field.startswith("sprint_") and predicted is None and actual is None:
            continue
        position = positions.get(str(predicted)) if field in PLACEMENT_TARGETS else None
        unknown = historical and field in PLACEMENT_TARGETS and actual is not None and position is None
        partial = {f: answers.get(f) if f == field else None for f in PREDICTION_FIELDS}
        partial["_race_positions"] = positions
        if field == "first_retirement_driver":
            partial["_first_retirement_drivers"] = list(first_retirement_winners(answers))
        points = None if unknown else calculate_prediction_points(prediction, partial)
        if actual is None:
            status, reason = "unavailable", "Фактический результат пока не установлен; пункт не учитывается в максимуме."
        elif unknown:
            status, reason = "unknown", "Полная классификация при старом расчёте не сохранена; баллы этого пункта нельзя достоверно восстановить."
        elif field == "first_retirement_driver" and str(predicted).upper() in first_retirement_winners(answers):
            status, reason = "exact", f"Один из пилотов первой группы схода: +{points}."
        elif predicted == actual:
            status, reason = "exact", f"Точное совпадение: +{points}."
        elif points:
            status, reason = "partial", f"Ваш пилот финишировал P{position}; отклонение от P{PLACEMENT_TARGETS[field]}: {abs(position-PLACEMENT_TARGETS[field])}. +{points}."
        else:
            status, reason = "miss", "Нет совпадения в пределах начисления баллов: +0."
        display_actual = sorted(first_retirement_winners(answers)) if field == "first_retirement_driver" and actual is not None else actual
        items.append({"key":field,"label":rule["label"],"predicted":predicted,"actual":display_actual,
                      "position":position,"points":points,"maximum":rule["exact"] if actual is not None else 0,
                      "status":status,"reason":reason,"rule":rule})
    return items


def historical_prediction_breakdown(prediction, answers):
    """Restore missing detail from saved results without changing historic totals."""
    snapshot = dict(prediction).get("breakdown_json")
    fresh = prediction_breakdown(prediction, answers, historical=True)
    if not snapshot:
        items = fresh
        reconstructed = {item["key"] for item in items}
    else:
        fresh_by_key = {item["key"]: item for item in fresh}
        items, reconstructed = [], set()
        for item in json.loads(snapshot):
            replacement = fresh_by_key.get(item["key"])
            # Older recovery code blanked every historic award, including exact
            # matches whose results were already saved. Real saved awards win.
            if (item["status"] == "unknown" and item["points"] is None
                    and item["reason"] == "Историческая разбивка не сохранена; прежний итог не изменён."
                    and replacement is not None):
                item = replacement
                reconstructed.add(item["key"])
            items.append(item)
    total = dict(prediction).get("points")
    known = sum(item["points"] for item in items if item["points"] is not None)
    complete = all(item["points"] is not None for item in items)
    if total is not None and (known > total or (complete and known != total)):
        # A different scoring version may have produced the saved total. Keep
        # actual saved awards, but do not claim newly inferred awards as history.
        for item in items:
            if item["key"] in reconstructed and item["actual"] is not None and item["points"] is not None:
                item.update(points=None, status="unknown", reason=(
                    "Разбивка по текущим правилам не совпадает с сохранённым итогом. "
                    "Исторические баллы сохранены; подтверждение фактов гонки не требуется."
                ))
    return items


async def get_personal_prediction_review(user_id: int, season: int, round_num: int):
    if not db.conn:
        await db.connect()
    row = await (await db.conn.execute("SELECT * FROM race_predictions WHERE user_id=? AND season=? AND round=?", (user_id,season,round_num))).fetchone()
    if not row:
        return None
    actual = await (await db.conn.execute("SELECT * FROM prediction_round_results WHERE season=? AND round=?", (season,round_num))).fetchone()
    # A rolling deployment may read a database not yet migrated by the new worker.
    # Missing snapshots use the same read-only fallback as historic NULL values.
    items = historical_prediction_breakdown(row, dict(actual) if actual else {})
    complete = all(i["points"] is not None for i in items) and row["points"] is not None and sum(i["points"] for i in items) == row["points"]
    title_answers = json.loads(dict(row).get('championship_json') or 'null')
    race_facts = json.loads(dict(actual).get('race_facts_json') or 'null') if actual else None
    if title_answers and actual and not (race_facts or {}).get('championship'):
        from app.services.championship import confirmed_titles
        title_result = await confirmed_titles(int(season), int(round_num))
        if title_result:
            race_facts = {**(race_facts or {}), 'championship': title_result}
    from app.services.coins import round_details
    reward=await round_details(db.conn,season,round_num,user_id)
    return {**({"coins":reward} if reward else {}),"season":season,"round":round_num,"event_name":actual["event_name"] if actual else f"Этап {round_num}",
            "points":row["points"],"max_points":row["max_points"],"scored_at":row["scored_at"],
            "complete":complete,"items":items,
            "championship": title_answers, "race_facts": race_facts}


async def score_prediction_round(
    season: int,
    round_num: int,
    event_name: str,
    answers: dict[str, Any],
) -> dict[str, Any]:
    available_fields = [field for field in PREDICTION_FIELDS if answers.get(field) is not None]
    max_points = sum(EXACT_POINTS[field] for field in available_fields)
    if not db.conn:
        await db.connect()

    result_values = [answers.get(field) for field in PREDICTION_FIELDS]
    async with db.transaction() as conn:
        await conn.execute(
            """
            INSERT INTO prediction_round_results(
                season, round, event_name, sprint_pole_driver, sprint_winner_driver,
                pole_driver, winner_driver, second_driver,
                third_driver, fourth_driver, fifth_driver, fastest_lap_driver,
                first_retirement_driver, safety_car, max_points
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(season, round) DO UPDATE SET
                event_name=excluded.event_name,
                sprint_pole_driver=excluded.sprint_pole_driver,
                sprint_winner_driver=excluded.sprint_winner_driver,
                pole_driver=excluded.pole_driver,
                winner_driver=excluded.winner_driver,
                second_driver=excluded.second_driver,
                third_driver=excluded.third_driver,
                fourth_driver=excluded.fourth_driver,
                fifth_driver=excluded.fifth_driver,
                fastest_lap_driver=excluded.fastest_lap_driver,
                first_retirement_driver=excluded.first_retirement_driver,
                safety_car=excluded.safety_car,
                max_points=excluded.max_points,
                calculated_at=CURRENT_TIMESTAMP
            """,
            (int(season), int(round_num), event_name, *result_values, max_points),
        )
        saved_facts = dict(answers.get("_race_facts") or {})
        if answers.get('_championship') is not None:
            saved_facts['championship'] = answers['_championship']
        if answers.get("_race_positions"):
            saved_facts["race_positions"] = dict(answers["_race_positions"])
        await conn.execute(
            "UPDATE prediction_round_results SET race_facts_json=? WHERE season=? AND round=?",
            (json.dumps(saved_facts or None, ensure_ascii=False), int(season), int(round_num)),
        )
        async with conn.execute(
            "SELECT user_id, " + ", ".join(PREDICTION_FIELDS) +
            " FROM race_predictions WHERE season = ? AND round = ?",
            (int(season), int(round_num)),
        ) as cursor:
            predictions = await cursor.fetchall()
        def updates():
            for prediction in predictions:
                items = prediction_breakdown(prediction, answers)
                yield (sum(item["points"] for item in items), max_points,
                       json.dumps(items, ensure_ascii=False), prediction["user_id"], int(season), int(round_num))

        await conn.executemany(
            """UPDATE race_predictions SET points = ?, max_points = ?, breakdown_json = ?, scored_at = CURRENT_TIMESTAMP
               WHERE user_id = ? AND season = ? AND round = ?""",
            updates(),
        )
        from app.services.coins import settle
        await settle(conn,season,round_num)

    return {"max_points": max_points, "available_fields": available_fields, "scored": len(predictions)}


async def get_stage_top(season: int, round_num: int, limit: int = 3) -> list[dict[str, Any]]:
    if not db.conn:
        await db.connect()
    rows=await stage_top(db.conn,season,round_num,limit)
    return [{k:v for k,v in row.items() if k!='user_id'} for row in rows]


async def stage_top(conn,season,round_num,limit):
    async with conn.execute(
        """
        SELECT rp.user_id, pp.display_name, rp.points, rp.max_points
        FROM race_predictions rp
        JOIN prediction_profiles pp ON pp.user_id = rp.user_id
        WHERE rp.season = ? AND rp.round = ? AND rp.points IS NOT NULL
        ORDER BY rp.points DESC, rp.updated_at ASC, pp.display_name COLLATE NOCASE, rp.user_id
        LIMIT ?
        """,
        (int(season), int(round_num), int(limit)),
    ) as cursor:
        return [dict(row) for row in await cursor.fetchall()]


async def get_prediction_leaderboard(season: int | None = None) -> dict[str, Any]:
    if not db.conn:
        await db.connect()
    async with db.conn.execute(
        "SELECT MAX(season) AS season FROM prediction_round_results"
    ) as cursor:
        latest_round = await cursor.fetchone()
    leaderboard_season = int(latest_round["season"]) if latest_round and latest_round["season"] else datetime.now(timezone.utc).year
    if season is not None:
        leaderboard_season = int(season)

    board = await prediction_standings(db.conn, leaderboard_season)
    from app.services.user_profiles import identities
    people = await identities(db)
    board["entries"] = [{**entry, **people[entry["user_id"]]} for entry in board["entries"]
                        if entry["user_id"] in people]
    from app.services.prediction_social import add_history_stats
    await add_history_stats(db.conn, board)
    return board


async def prediction_standings(conn, leaderboard_season: int) -> dict[str, Any]:
    """Same public ordering for the API and the worker's read transaction."""
    async with conn.execute(
        """
        SELECT pp.user_id, pp.display_name
        FROM prediction_profiles pp JOIN users u ON u.id=pp.user_id
        WHERE u.archived_at IS NULL
        ORDER BY pp.display_name COLLATE NOCASE, pp.user_id
        """
    ) as cursor:
        participants = [dict(row) for row in await cursor.fetchall()]

    async with conn.execute(
        """
        SELECT rp.user_id, rp.season, rp.round, rp.points, rp.max_points,
               rr.event_name
        FROM race_predictions rp
        LEFT JOIN prediction_round_results rr
          ON rr.season = rp.season AND rr.round = rp.round
        WHERE rp.points IS NOT NULL AND rp.season = ?
        ORDER BY rp.season, rp.round
        """,
        (leaderboard_season,),
    ) as cursor:
        score_rows = [dict(row) for row in await cursor.fetchall()]

    async with conn.execute(
        """
        SELECT season, round, event_name, max_points
        FROM prediction_round_results
        WHERE season = ?
        ORDER BY season, round
        """,
        (leaderboard_season,),
    ) as cursor:
        rounds = [dict(row) for row in await cursor.fetchall()]

    round_max: dict[tuple[int, int], int] = {}
    by_user: dict[int, list[dict[str, Any]]] = {}
    for row in score_rows:
        key = (int(row["season"]), int(row["round"]))
        round_max[key] = max(round_max.get(key, 0), int(row["points"] or 0))
        by_user.setdefault(int(row["user_id"]), []).append(row)

    for participant in participants:
        history = by_user.get(int(participant["user_id"]), [])
        total_points = sum(int(row["points"] or 0) for row in history)
        participant["total_points"] = total_points
        participant["rounds_scored"] = len(history)
        participant["best_points"] = max((int(row["points"] or 0) for row in history), default=0)
        participant["average_points"] = round(total_points / len(history), 1) if history else 0.0
        participant["wins"] = sum(
            1
            for row in history
            if int(row["points"] or 0) > 0
            and int(row["points"] or 0)
            == round_max[(int(row["season"]), int(row["round"]))]
        )
        participant["history"] = [
            {
                **row,
                "short_code": event_short_code(row.get("event_name"), int(row["round"])),
            }
            for row in history
        ]

    participants.sort(
        key=lambda item: (
            -int(item["total_points"]),
            -int(item["wins"]),
            -int(item["best_points"]),
            str(item["display_name"]).casefold(),
        )
    )
    for place, participant in enumerate(participants, start=1):
        participant["place"] = place

    return {
        "season": leaderboard_season,
        "entries": participants,
        "rounds": [
            {
                **round_info,
                "short_code": event_short_code(
                    round_info.get("event_name"),
                    int(round_info["round"]),
                ),
            }
            for round_info in rounds
        ],
    }


async def get_notification_state(season: int, round_num: int) -> dict[str, bool]:
    if not db.conn:
        await db.connect()
    async with db.conn.execute(
        "SELECT opened_sent, results_sent, closing_sent FROM prediction_notification_state WHERE season=? AND round=?",
        (int(season), int(round_num)),
    ) as cursor:
        row = await cursor.fetchone()
    return {
        "opened_sent": bool(row["opened_sent"]) if row else False,
        "closing_sent": bool(row["closing_sent"]) if row else False,
        "results_sent": bool(row["results_sent"]) if row else False,
    }


async def mark_notification_state(season: int, round_num: int, field: str) -> None:
    if field not in {"opened_sent", "results_sent", "closing_sent"}:
        raise ValueError("Некорректное поле состояния уведомления")
    if not db.conn:
        await db.connect()
    async with db.transaction() as conn:
        await conn.execute(
            f"""
            INSERT INTO prediction_notification_state(season, round, {field}) VALUES(?, ?, 1)
            ON CONFLICT(season, round) DO UPDATE SET {field}=1
            """,
            (int(season), int(round_num)),
        )
