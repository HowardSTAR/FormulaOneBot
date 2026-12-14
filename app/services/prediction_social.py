"""Private season summaries and opt-in score-only leagues."""
import json
import secrets
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from app.services import prediction_service as predictions


def previous_places(entries, before_round):
    """Reconstruct the same points/wins/best/name tie-break before a round."""
    rows = [{**e, "history": [h for h in e["history"] if h["round"] < before_round]} for e in entries]
    best = {}
    for e in rows:
        for h in e["history"]:
            best[h["round"]] = max(best.get(h["round"], 0), h["points"])
    def key(e):
        points = [h["points"] for h in e["history"]]
        wins = sum(h["points"] > 0 and h["points"] == best[h["round"]] for h in e["history"])
        return (-sum(points), -wins, -max(points, default=0), e["display_name"].casefold())
    return {e["user_id"]: i for i, e in enumerate(sorted(rows, key=key), 1) if e["history"]}


async def personal_season(user_id: int):
    board = await predictions.get_prediction_leaderboard()
    own = next((e for e in board["entries"] if e["user_id"] == user_id), None)
    history = own["history"] if own else []
    reviews = [await predictions.get_personal_prediction_review(user_id, r["season"], r["round"]) for r in history]
    categories = {}
    for review in reviews:
        for item in (review or {}).get("items", []):
            if item["status"] not in {"exact", "partial", "miss"}:
                continue
            category = categories.setdefault(item["key"], {"label": item["label"], "exact": 0, "known": 0})
            category["known"] += 1
            category["exact"] += int(item["status"] == "exact")
    achievements = []
    db = predictions.db
    saved = await (await db.conn.execute("SELECT 1 FROM race_predictions WHERE user_id=? LIMIT 1", (user_id,))).fetchone()
    if saved:
        achievements.append("Первый сохранённый прогноз")
    if any(all(any(i["key"] == k and i["status"] == "exact" for i in (r or {}).get("items", [])) for k in ("winner_driver", "second_driver", "third_driver")) for r in reviews):
        achievements.append("Точно угаданный подиум")
    last_round = max((r["round"] for r in board["rounds"]), default=None)
    previous = previous_places(board["entries"], last_round) if last_round else {}
    higher = [e["total_points"] - own["total_points"] for e in board["entries"] if own and e["total_points"] > own["total_points"]]
    return {"season": board["season"], "history": history, "best_points": own["best_points"] if own else None,
            "average_points": own["average_points"] if history else None, "place": own["place"] if own and history else None,
            "categories": list(categories.values()), "achievements": achievements,
            "latest": reviews[-1] if reviews else None,
            "place_change": previous[user_id] - own["place"] if own and user_id in previous else None,
            "gap_to_higher": min(higher) if higher else None,
            "previous_points": history[-2]["points"] if len(history) > 1 else None}


async def _connection():
    db = predictions.db
    if not db.conn:
        await db.connect()
    return db


async def list_leagues(user_id: int):
    db = await _connection()
    rows = await (await db.conn.execute(
        "SELECT l.id,l.name,l.owner_id,l.invite_token,l.invite_expires,l.mode,l.season,l.rounds_json FROM prediction_leagues l "
        "JOIN prediction_league_members m ON m.league_id=l.id WHERE m.user_id=? ORDER BY l.id DESC", (user_id,)
    )).fetchall()
    return [{"id": r["id"], "name": r["name"], "owner": r["owner_id"] == user_id,
             "invite_token": r["invite_token"] if r["owner_id"] == user_id else None,
             "invite_expires": r["invite_expires"] if r["owner_id"] == user_id else None,
             "mode": r['mode'], "season": r['season'], "rounds": json.loads(r['rounds_json'] or '[]')} for r in rows]


async def create_league(user_id: int, name: str, mode: str = 'season'):
    name = " ".join(name.split())
    if not 2 <= len(name) <= 50:
        raise ValueError("Название должно содержать от 2 до 50 символов")
    if not (await predictions.get_prediction_profile(user_id))["completed"]:
        raise ValueError("Сначала задайте имя участника в прогнозах")
    db = await _connection()
    if mode not in {'season', 'cup'}:
        raise ValueError('Неизвестный формат лиги')
    season, selected_rounds = None, []
    if mode == 'cup':
        now = datetime.now(timezone.utc)
        season = now.year
        schedule = await predictions.get_season_schedule_short_async(season) or []
        for event in sorted(schedule, key=lambda event: int(event['round'])):
            _, deadline = predictions.get_prediction_window(event)
            if not event.get('is_cancelled') and deadline and deadline > now:
                selected_rounds.append({'round': int(event['round']), 'event_name': event.get('event_name') or f"Этап {event['round']}"})
        selected_rounds = selected_rounds[:3]
        if len(selected_rounds) < 3:
            raise ValueError('В расписании осталось меньше трёх этапов с открытым дедлайном. Создайте сезонную лигу.')
    async with db.transaction() as conn:
        count = await (await conn.execute("SELECT COUNT(*) FROM prediction_leagues WHERE owner_id=?", (user_id,))).fetchone()
        if count[0] >= 10:
            raise ValueError("Можно создать не более 10 лиг")
        cursor = await conn.execute(
            "INSERT INTO prediction_leagues(name,owner_id,invite_token,invite_expires,mode,season,rounds_json) VALUES(?,?,?,?,?,?,?)",
            (name, user_id, secrets.token_urlsafe(32), (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(), mode, season, json.dumps(selected_rounds)))
        league_id = cursor.lastrowid
        await conn.execute("INSERT INTO prediction_league_members(league_id,user_id) VALUES(?,?)", (league_id, user_id))
    return {"id": league_id}


async def join_league(user_id: int, token: str):
    if not (await predictions.get_prediction_profile(user_id))["completed"]:
        raise ValueError("Сначала задайте имя участника в прогнозах")
    db = await _connection()
    async with db.transaction() as conn:
        league = await (await conn.execute("SELECT id FROM prediction_leagues WHERE invite_token=? AND invite_expires>?", (token, datetime.now(timezone.utc).isoformat()))).fetchone()
        if not league:
            raise ValueError("Приглашение недействительно или истекло")
        existing = await (await conn.execute("SELECT 1 FROM prediction_league_members WHERE league_id=? AND user_id=?", (league["id"], user_id))).fetchone()
        if not existing:
            count = await (await conn.execute("SELECT COUNT(*) FROM prediction_league_members WHERE league_id=?", (league["id"],))).fetchone()
            if count[0] >= 100:
                raise ValueError("В лиге уже 100 участников")
            await conn.execute("INSERT INTO prediction_league_members(league_id,user_id) VALUES(?,?)", (league["id"], user_id))
    return {"id": league["id"]}


async def league_scores(user_id: int, league_id: int, season: int | None = None):
    db = await _connection()
    member = await (await db.conn.execute("SELECT 1 FROM prediction_league_members WHERE league_id=? AND user_id=?", (league_id, user_id))).fetchone()
    if not member:
        raise PermissionError("Лига доступна только её участникам")
    members = {r[0] for r in await (await db.conn.execute("SELECT user_id FROM prediction_league_members WHERE league_id=?", (league_id,))).fetchall()}
    league = await (await db.conn.execute('SELECT * FROM prediction_leagues WHERE id=?', (league_id,))).fetchone()
    selected_season = league['season'] if league['season'] is not None else season
    board = deepcopy(await predictions.get_prediction_leaderboard(selected_season))
    board["entries"] = [e for e in board["entries"] if e["user_id"] in members]
    if league['mode'] == 'cup':
        rounds = json.loads(league['rounds_json'])
        allowed = {r['round'] for r in rounds}
        board['rounds'] = [r for r in board['rounds'] if r['round'] in allowed]
        board['cup_rounds'] = rounds
        for entry in board['entries']:
            entry['history'] = [h for h in entry['history'] if h['round'] in allowed]
            scores = [h['points'] for h in entry['history']]
            entry['total_points'] = sum(scores)
            entry['best_points'] = max(scores, default=0)
            entry['average_points'] = round(sum(scores) / len(scores), 2) if scores else 0
            entry['rounds_scored'] = len(scores)
        best = {}
        for entry in board['entries']:
            for result in entry['history']:
                best[result['round']] = max(best.get(result['round'], 0), result['points'])
        for entry in board['entries']:
            entry['wins'] = sum(result['points'] > 0 and result['points'] == best[result['round']] for result in entry['history'])
    board['mode'] = league['mode']
    latest = max((h["round"] for e in board["entries"] for h in e["history"]), default=None)
    current_places = previous_places(board["entries"], latest + 1) if latest else {}
    board["entries"].sort(key=lambda e: (current_places.get(e["user_id"], float('inf')), e["display_name"].casefold()))
    for place, entry in enumerate(board["entries"], 1):
        entry["place"] = place
    previous = previous_places(board["entries"], latest) if latest else {}
    for entry in board["entries"]:
        entry["place_change"] = previous[entry["user_id"]] - entry["place"] if entry["user_id"] in previous else None
    # Leaderboard contains scores only; never serialize race_predictions rows here.
    return board


async def personal_league_summaries(user_id: int, season: int, page: int = 0):
    """All memberships, with a bounded score-only preview for private bot replies."""
    from app.services.user_profiles import identities, supporter_league
    database = await _connection()
    leagues = await list_leagues(user_id)
    person = (await identities(database)).get(user_id, {})
    if person.get('supporter'):
        leagues.insert(0, {'id': 'supporters', 'name': 'Лига подписчиков · Клуб TurboTears'})
    page_size = 3
    pages = max(1, (len(leagues) + page_size - 1) // page_size)
    page = min(max(0, page), pages - 1)
    summaries = []
    for league in leagues[page * page_size:(page + 1) * page_size]:
        if league['id'] == 'supporters':
            # Resolve access again in the same service used by the Mini App.
            try:
                board = await supporter_league(user_id, season)
            except PermissionError:
                continue
        else:
            board = await league_scores(user_id, league['id'], season)
        def score(entry):
            return {key: entry[key] for key in ('user_id', 'display_name', 'place', 'total_points')}
        own = next((entry for entry in board['entries'] if entry['user_id'] == user_id), None)
        summaries.append({'id': league['id'], 'name': league['name'], 'season': board['season'],
                          'mode': board.get('mode', 'season'), 'participants': len(board['entries']),
                          'top': [score(entry) for entry in board['entries'][:3]],
                          'own': score(own) if own else None})
    return {'leagues': summaries, 'page': page, 'pages': pages, 'total': len(leagues)}


async def manage_league(user_id: int, league_id: int, action: str):
    db = await _connection()
    async with db.transaction() as conn:
        league = await (await conn.execute("SELECT owner_id FROM prediction_leagues WHERE id=?", (league_id,))).fetchone()
        if not league:
            raise PermissionError("Лига недоступна")
        if action == "rotate":
            if league[0] != user_id:
                raise PermissionError("Только создатель может обновить приглашение")
            await conn.execute("UPDATE prediction_leagues SET invite_token=?,invite_expires=? WHERE id=?", (secrets.token_urlsafe(32), (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(), league_id))
        elif action == "leave":
            if league[0] == user_id:
                raise ValueError("Создатель не может покинуть собственную лигу")
            await conn.execute("DELETE FROM prediction_league_members WHERE league_id=? AND user_id=?", (league_id, user_id))
    return {"status": "ok"}


async def add_history_stats(conn, board):
    """Enrich only the read model. Shared GP positions follow StageScores."""
    entries = board["entries"]
    prefs = {
        row["user_id"]: row
        for row in await conn.execute_fetchall(
            "SELECT user_id,team,season FROM fan_preferences WHERE publish_results=1"
        )
    }
    from app.services.hub import enabled

    public_profiles = {
        r[0]
        for r in await conn.execute_fetchall(
            """SELECT DISTINCT s.owner_id FROM engagement_shares s
        JOIN engagement_share_consents c ON c.token=s.token
        WHERE s.kind='profile' AND s.revoked=0 AND s.expires>?""",
            (time.time(),),
        )
    }
    if enabled("coins"):
        policies = {
            r["round"]: json.loads(r["policy"])
            for r in await conn.execute_fetchall(
                "SELECT round,policy FROM tt_rounds WHERE season=? AND revision>0", (board["season"],)
            )
        }
        for event in board["rounds"]:
            if event["round"] in policies:
                event["rewards"] = policies[event["round"]]
    awards = (
        {
            (r["user_id"], r["round"]): r
            for r in await conn.execute_fetchall(
                "SELECT * FROM tt_awards WHERE season=?", (board["season"],)
            )
        }
        if enabled("coins")
        else {}
    )
    stages = {}
    for entry in entries:
        pref = prefs.get(entry["user_id"])
        entry.update(
            published=bool(pref),
            public_profile=entry["user_id"] in public_profiles,
            podiums=0,
            team=pref["team"] if pref and pref["season"] == board["season"] else None,
        )
        for item in entry["history"]:
            if (entry["user_id"], item["round"]) in awards:
                award = awards[entry["user_id"], item["round"]]
                item["coins"] = award["prize"] + award["bonus"]
                if award["bonus"]:
                    item["bonus"] = award["bonus"]
            stages.setdefault(item["round"], []).append((entry, item))
    previous = {}
    for rnd in sorted(stages):
        places = previous_places(entries, rnd + 1)
        last_score = None
        for index, (entry, item) in enumerate(sorted(stages[rnd], key=lambda pair: -pair[1]["points"]), 1):
            if last_score != item["points"]:
                position = index
                last_score = item["points"]
            item["stage_place"] = position
            entry["podiums"] += int(position <= 3)
            uid = entry["user_id"]
            if uid in previous:
                item["place_change"] = previous[uid] - places[uid]
        if rnd == max(stages):
            for entry in entries:
                uid = entry["user_id"]
                if uid in previous:
                    entry["place_change"] = previous[uid] - entry["place"]
        previous = places
