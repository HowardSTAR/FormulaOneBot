"""Price TT Coin outcomes in hundredths. The client never sets a price."""

import asyncio
import json
import math
import statistics
import time
from collections import Counter, defaultdict
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.db import db
from app.services.hub import one
from app.services.prediction_service import (
    PLACEMENT_FIELDS,
    PREDICTION_FIELDS,
    SPRINT_FIELDS,
    parse_utc,
)

MARKETS = (*PREDICTION_FIELDS, "contest")
RACE_WEIGHTS = {
    "long": 20,
    "recent": 22,
    "team": 20,
    "qualifying": 12,
    "circuit": 10,
    "teammate": 10,
    "gains": 6,
}
QUALIFYING_WEIGHTS = {"long": 24, "recent": 22, "team": 18, "qualifying": 16, "circuit": 10, "teammate": 10}
RATING_WEIGHTS = {"form": 35, "accuracy": 25, "top10": 15, "podium": 10, "wins": 10, "consistency": 5}
Percent = Annotated[int, Field(ge=0, le=100)]


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = True
    markets: list[str] = list(MARKETS)
    minimum: int = Field(1, ge=1, le=10000)
    maximum: int = Field(100, ge=1, le=10000)
    per_round: int = Field(500, ge=1, le=120000)
    max_odds: int = Field(50, ge=2, le=500)
    margin: int = Field(5, ge=0, le=30)
    allow_self: bool = False
    trials: int = Field(12000, ge=1000, le=50000)
    refresh_minutes: int = Field(15, ge=5, le=180)
    refund_hours: int = Field(72, ge=12, le=336)
    safety_prior: int = Field(50, ge=1, le=99)
    safety_history: int = Field(40, ge=1, le=200)
    sprint_distance: int = Field(33, ge=1, le=100)
    rating_seasons: int = Field(2, ge=1, le=10)
    recent_stages: int = Field(5, ge=1, le=30)
    newcomer: Percent = 50
    smoothing: int = Field(5, ge=1, le=50)
    sensitivity: int = Field(5, ge=1, le=10)
    race_weights: dict[str, Percent] = RACE_WEIGHTS
    qualifying_weights: dict[str, Percent] = QUALIFYING_WEIGHTS
    rating_weights: dict[str, Percent] = RATING_WEIGHTS

    @model_validator(mode="after")
    def consistent(self):
        if not self.minimum <= self.maximum <= self.per_round:
            raise ValueError("Проверьте лимиты ставок")
        if not set(self.markets) <= set(MARKETS) or len(set(self.markets)) != len(self.markets):
            raise ValueError("Неизвестный или повторный исход")
        for group, keys in [
            (self.race_weights, RACE_WEIGHTS),
            (self.qualifying_weights, QUALIFYING_WEIGHTS),
            (self.rating_weights, RATING_WEIGHTS),
        ]:
            if group.keys() != keys.keys() or sum(group.values()) != 100:
                raise ValueError("Сумма весов каждой модели должна быть 100%")
        return self


async def config(conn):
    row = await one(conn, "SELECT rules,version FROM tt_bet_config WHERE id=1")
    return Rules.model_validate_json(row["rules"]), row["version"]


def price(p, rules):
    if p <= 0:
        return rules.max_odds * 100
    return max(100, min(rules.max_odds * 100, int((100 - rules.margin) / p + 0.5)))


def race_prices(inputs, rules, safety, sprint=False):
    from app.services.prediction_model import simulate

    def run(session, short=False):
        weights = rules.race_weights if session == "race" else rules.qualifying_weights
        return simulate(
            inputs["roster"],
            inputs["history"],
            session,
            inputs["current"],
            inputs["weather"].get("rain"),
            trials=rules.trials,
            news=inputs["news"],
            betting=True,
            weights=weights,
            seed=73 if short else 42,
            distance=rules.sprint_distance / 100 if short and session == "race" else 1,
        )

    race = run("race")
    result = {
        field: {code: price(r["places"][i], rules) for code, r in race.items()}
        for i, field in enumerate(PLACEMENT_FIELDS)
    }
    for field, key in [("fastest_lap_driver", "fastest"), ("first_retirement_driver", "first")]:
        result[field] = {code: price(r[key], rules) for code, r in race.items()}
    if sum(h["session"] == "qualifying" for h in inputs["history"]) >= 3:
        result["pole_driver"] = {code: price(r["places"][0], rules) for code, r in run("qualifying").items()}
        if sprint:
            # Separate sample for sprint qualifying, using the same qualifying pace model.
            result["sprint_pole_driver"] = {
                c: price(r["places"][0], rules) for c, r in run("qualifying", True).items()
            }
    if sprint:
        result["sprint_winner_driver"] = {
            c: price(r["places"][0], rules) for c, r in run("race", True).items()
        }
    result["safety_car"] = {"1": price(safety, rules), "0": price(1 - safety, rules)}
    return result


async def refresh(context, rules, version):
    from app.services.prediction_analytics import prepare_forecast

    key = context["season"], context["round"]
    now = int(time.time())
    last = await one(db.conn, "SELECT generated,version FROM tt_odds WHERE season=? AND round=?", key)
    if last and last["version"] == version and now - last["generated"] < 60 * rules.refresh_minutes:
        return
    snapshot = await prepare_forecast(*key, "race", include_practice=True)
    results = await db.conn.execute_fetchall(
        """SELECT safety_car FROM prediction_round_results WHERE safety_car IS NOT NULL
           AND (season,round)<(?,?) ORDER BY season DESC, round DESC LIMIT ?""",
        (*key, rules.safety_history),
    )
    p = (sum(r[0] for r in results) + 2 * rules.safety_prior / 100) / (len(results) + 2)
    sprint = parse_utc(context.get("sprint_deadline_utc"))
    prices = await asyncio.to_thread(
        race_prices, snapshot["inputs"], rules, p, bool(sprint and now < sprint.timestamp())
    )
    async with db.transaction() as conn:
        await conn.execute(
            """INSERT INTO tt_odds VALUES(?,?,?,?,?) ON CONFLICT(season,round) DO UPDATE SET
               prices=excluded.prices,version=excluded.version,generated=excluded.generated
               WHERE tt_odds.generated<=excluded.generated""",
            (*key, now, version, json.dumps(prices)),
        )


def strength(rows, rules):
    if not rows:
        return rules.newcomer
    accuracy = [r["points"] / r["max_points"] for r in rows]
    metrics = {
        "form": statistics.mean(accuracy[: rules.recent_stages]),
        "accuracy": statistics.mean(accuracy),
        "top10": statistics.mean(int(r["place"] <= 10) for r in rows),
        "podium": statistics.mean(int(r["place"] <= 3) for r in rows),
        "wins": statistics.mean(int(r["place"] == 1) for r in rows),
        "consistency": max(0, 1 - 2 * statistics.pstdev(accuracy)),
    }
    rating = sum(metrics[k] * weight for k, weight in rules.rating_weights.items())
    return (rating * len(rows) + rules.newcomer * rules.smoothing) / (len(rows) + rules.smoothing)


async def entrants(conn, key, rules, joining=None):
    # Include the bettor in the denominator when their first submission is
    # still in the form. Never query this round's unpublished answers.
    people = await conn.execute_fetchall(
        """SELECT p.user_id, p.display_name FROM prediction_profiles p JOIN users u ON u.id=p.user_id
           WHERE u.archived_at IS NULL AND (p.user_id=? OR EXISTS
           (SELECT 1 FROM race_predictions r WHERE r.season=? AND r.round=? AND r.user_id=p.user_id))
           ORDER BY p.user_id""",
        (joining or 0, *key),
    )
    if len(people) < 2:
        return []
    history = defaultdict(list)
    for row in await conn.execute_fetchall(
        """SELECT r.user_id,r.points,r.max_points,row_number() OVER
            (PARTITION BY r.season,r.round ORDER BY r.points DESC,r.updated_at,lower(p.display_name),r.user_id) AS place
           FROM race_predictions r JOIN prediction_profiles p USING(user_id)
           WHERE r.season>=? AND (r.season,r.round)<(?,?) AND r.points IS NOT NULL AND r.max_points>0
           ORDER BY r.season DESC,r.round DESC""",
        (key[0] - rules.rating_seasons + 1, *key),
    ):
        history[row["user_id"]].append(row)
    weights = {uid: math.exp(rules.sensitivity * strength(history[uid], rules) / 100) for uid, _ in people}
    total = sum(weights.values())
    duplicates = Counter(name.casefold() for _, name in people)
    return sorted(
        [
            {
                "id": str(uid),
                "name": name if duplicates[name.casefold()] == 1 else f"{name} · #{uid}",
                "odds": price(weights[uid] / total, rules),
            }
            for uid, name in people
        ],
        key=lambda r: (r["odds"], r["name"]),
    )


async def prices(conn, context, rules, version, now):
    row = await one(
        conn,
        "SELECT * FROM tt_odds WHERE season=? AND round=? AND version=?",
        (context["season"], context["round"], version),
    )
    if not row or now - row["generated"] > rules.refresh_minutes * 120:
        return {}
    result = json.loads(row["prices"])
    if context.get("race_day_exception") or context.get("pole_closed"):
        result.pop("pole_driver", None)
    sprint = parse_utc(context.get("sprint_deadline_utc"))
    if not context.get("has_sprint") or not sprint or now >= sprint.timestamp():
        for k in SPRINT_FIELDS:
            result.pop(k, None)
    return {k: v for k, v in result.items() if k in rules.markets}
