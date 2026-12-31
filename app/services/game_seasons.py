"""Calendar-year rankings. PostgreSQL stamps all three games with CURRENT_TIMESTAMP (UTC)."""
from datetime import datetime, timezone

FIRST_SEASON = 2026


def current_season() -> int:
    return datetime.now(timezone.utc).year


def season_metadata(season: int | None) -> dict:
    current = current_season()
    selected = current if season is None else season
    if not FIRST_SEASON <= selected <= current:
        raise ValueError("Unavailable game season")
    return {"season": selected, "current_season": current,
            "seasons": list(range(current, FIRST_SEASON - 1, -1))}


def bounds(season: int) -> tuple[str, str]:
    return f"{season}-01-01 00:00:00", f"{season + 1}-01-01 00:00:00"


async def standings(conn, season, *, track_id=None, mode=None, difficulty=None, snapshot=None, limit=None):
    """Select one public best per participant *after* filtering season and variant."""
    params = list(bounds(season))
    conditions = ["datetime(s.created_at) >= ?", "datetime(s.created_at) < ?"]
    if snapshot is not None:
        conditions.append("datetime(s.created_at) <= datetime(?)")
        params.append(snapshot.isoformat())
    order = "time_ms"
    table = "reaction_leaderboard_scores"
    if track_id is not None:
        table = "race_game_scores"
        conditions.append("s.track_id = ?")
        params.append(track_id)
    elif mode is not None:
        table = "reflex_grid_scores"
        order = "score DESC, time_ms" if mode == "timed" else "time_ms, score DESC"
        conditions.extend(["s.mode = ?", "s.difficulty = ?"])
        params.extend([mode, difficulty])
    async with conn.execute(f"""
        WITH attempts AS (
            SELECT s.telegram_id, p.display_name, s.time_ms, {'s.score' if mode else 'NULL'} AS score,
                   ROW_NUMBER() OVER (PARTITION BY s.telegram_id ORDER BY {order}, s.id) AS best
            FROM {table} s JOIN reaction_leaderboard_profiles p USING (telegram_id)
            WHERE p.leaderboard_opt_in = 1 AND {' AND '.join(conditions)}
        )
        SELECT telegram_id, display_name, time_ms, score, RANK() OVER (ORDER BY {order}) AS place
        FROM attempts WHERE best = 1 ORDER BY {order}, telegram_id {"LIMIT ?" if limit is not None else ""}
    """, (*params, limit) if limit is not None else params) as cursor:
        return await cursor.fetchall()
