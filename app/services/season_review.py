"""Publish the voted season summary to one configured Telegram channel."""
import asyncio
import html
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram.types import (
    BufferedInputFile, InputMediaPhoto, InputRichBlockParagraph, InputRichBlockPhoto,
    InputRichBlockSectionHeading, InputRichMessage,
)

from app.config import season_review_chat_id
from app.f1_data import get_driver_standings_async, get_race_results_async, get_season_schedule_short_async
from app.services.delivery_adapters import encode, queue_actions
from app.services.engagement import time_label
from app.services.race_recap import classified_rows
from app.services.telegram_outbox import connection
from app.utils.season_review_card import render_season_review_card
from app.utils.voting_window import voting_closes_at

RECOVERY_WINDOW = timedelta(days=30)


@dataclass
class Section:
    slug: str
    title: str
    subtitle: str
    rows: list[dict]


def _ranking(entries, metric):
    result = []
    previous = None
    place = 0
    for index, row in enumerate(entries, start=1):
        value = metric(row)
        if value != previous:
            place, previous = index, value
        result.append({**row, "place": place})
    return result


def _closed_season(schedule, now):
    events = [event for event in schedule if not event.get("is_cancelled") and not event.get("is_testing")]
    if not events or any(not event.get("race_start_utc") for event in events):
        return None
    dates = [voting_closes_at(event) for event in events]
    if any(date is None for date in dates):
        return None
    closes = max(dates)
    if not closes <= now < closes + RECOVERY_WINDOW:
        return None
    rounds = {int(event["round"]): event for event in events}
    return rounds, closes


async def _vote_sections(conn, season, events, standings, closes):
    round_ids = tuple(sorted(events))
    slots = ", ".join("?" for _ in round_ids)
    # Historic race ratings stay editable on the site. Use the finale's voting
    # cutoff for the annual publication and freeze the post in the outbox.
    criteria = (season, closes.isoformat(), *round_ids)
    async with conn.execute(
        f"""SELECT round, AVG(rating) AS average, COUNT(*) AS votes FROM race_votes
            WHERE season=? AND datetime(created_at)<datetime(?) AND round IN ({slots}) GROUP BY round
            ORDER BY average DESC, votes DESC, round""",
        criteria,
    ) as cursor:
        race_rows = await cursor.fetchall()
    async with conn.execute(
        f"""SELECT UPPER(driver_code) AS code, COUNT(*) AS votes FROM driver_votes
            WHERE season=? AND datetime(created_at)<datetime(?) AND round IN ({slots})
            GROUP BY UPPER(driver_code) ORDER BY votes DESC, code""",
        criteria,
    ) as cursor:
        driver_rows = await cursor.fetchall()
    names = {str(row.get("driverCode", "")).upper(): f"{row.get('givenName', '')} {row.get('familyName', '')}".strip()
             for row in standings}
    races = [{
        "name": events[row["round"]]["event_name"],
        "detail": " · ".join(filter(None, [events[row["round"]].get("location"), f"Оценок: {row['votes']}"])),
        "value": f"{row['average']:.2f}/5", "score": row["average"],
    } for row in race_rows]
    drivers = [{
        "name": names.get(row["code"]) or row["code"],
        "detail": row["code"] if names.get(row["code"]) else "",
        "value": str(row["votes"]), "score": row["votes"],
    } for row in driver_rows]
    return [
        Section("stages", "Рейтинг этапов", "Средняя оценка гонки по голосам сообщества", _ranking(races, lambda row: row["score"])),
        Section("drivers", "Рейтинг пилотов", "Всего голосов «Пилот дня» за сезон", _ranking(drivers, lambda row: row["score"])),
    ]


async def _game_sections(conn, season, closes):
    start = datetime(season, 1, 1, tzinfo=timezone.utc).isoformat()
    period = (start, closes.isoformat())
    configurations = (
        ("reaction", "Тест реакции", "Лучшее время реакции", "reaction_leaderboard_scores", "", (), False),
        ("reflex", "Reflex Grid", "На время · Лёгкий уровень", "reflex_grid_scores",
         "AND s.mode=? AND s.difficulty=?", ("timed", "easy"), True),
        ("emerald", "Emerald Loop", "Лучшее время на основной трассе", "race_game_scores",
         "AND s.track_id=?", ("emerald-loop-v2",), False),
    )
    sections = []
    for slug, title, subtitle, table, filters, params, timed_grid in configurations:
        # The same score ordering as the corresponding public rankings. The season
        # boundary is applied before selecting the personal best.
        order = "s.score DESC, s.time_ms" if timed_grid else "s.time_ms"
        ranking = "score DESC, time_ms" if timed_grid else "time_ms"
        async with conn.execute(
            f"""WITH eligible AS (
                    SELECT p.display_name, s.telegram_id, s.time_ms, {"s.score" if timed_grid else "NULL"} AS score,
                           ROW_NUMBER() OVER (PARTITION BY s.telegram_id ORDER BY {order}, s.id) AS best
                    FROM {table} s JOIN reaction_leaderboard_profiles p USING (telegram_id)
                    WHERE p.leaderboard_opt_in=1 AND datetime(s.created_at)>=datetime(?)
                    AND datetime(s.created_at)<datetime(?) {filters}
                )
                SELECT display_name, time_ms, score FROM eligible WHERE best=1
                ORDER BY {ranking}, telegram_id LIMIT 3""",
            (*period, *params),
        ) as cursor:
            rows = [{
                "name": (row["display_name"] or "").strip() or "Пилот",
                "detail": time_label(row["time_ms"]) if timed_grid else "",
                "value": str(row["score"]) if timed_grid else time_label(row["time_ms"]) if slug == "emerald" else f'{row["time_ms"]} мс',
                "score": (row["score"], row["time_ms"]) if timed_grid else row["time_ms"],
            } for row in await cursor.fetchall()]
        sections.append(Section(slug, title, subtitle, _ranking(rows, lambda row: row["score"])))
    return sections


def _post(season):
    title = f"Итоги сезона {season} в TurboTears"
    intro = ("Спасибо, что провели этот сезон с TurboTears! Вы оценивали гонки, выбирали пилотов дня "
             "и ставили рекорды в играх. Жду вас в следующем сезоне. А в межсезонье продолжим развивать проект. 🏁")
    return title, intro


async def _post_actions(season, sections):
    title, intro = _post(season)
    blocks = [InputRichBlockSectionHeading(text=title, size=2), InputRichBlockParagraph(text=intro)]
    album = []
    for index, section in enumerate(sections):
        leaders = section.rows[:3] if index >= 2 else [row for row in section.rows if row["place"] == 1]
        lines = [f"{row['place']}. {row['name'][:70]} · {row['value']}" for row in leaders[:3]]
        if len(leaders) > 3:
            lines.append("Остальные лидеры с таким же результатом указаны на карточке.")
        if not lines:
            lines.append("Нет результатов за сезон.")
        heading = section.title
        if leaders and index == 0:
            heading = "Лучшая гонка сезона" if len(leaders) == 1 else "Лучшие гонки сезона"
        elif leaders and index == 1:
            heading = "Пилот сезона" if len(leaders) == 1 else "Пилоты сезона"
        artwork = await asyncio.to_thread(render_season_review_card, season, section.title, section.subtitle, section.rows)
        photo = BufferedInputFile(artwork, filename=f"{season}-{section.slug}.png")
        blocks.extend([
            InputRichBlockSectionHeading(text=heading, size=3),
            InputRichBlockPhoto(photo=InputMediaPhoto(media=photo, parse_mode=None, show_caption_above_media=False)),
            InputRichBlockParagraph(text="\n".join(lines)),
        ])
        caption = f"<b>{html.escape(heading)}</b>\n" + html.escape("\n".join(lines))
        if index == 0:
            caption = f"<b>{html.escape(title)}</b>\n\n{html.escape(intro)}\n\n" + caption
        album.append(InputMediaPhoto(media=photo, caption=caption, parse_mode="HTML", show_caption_above_media=False))
    return [{"method": "send_rich_message", "kwargs": encode({
        "rich_message": InputRichMessage(blocks=blocks).model_dump(exclude_none=True),
        "_fallback_text": intro,
        "_fallback_actions": [{"method": "send_media_group", "kwargs": {"media": album}}],
    })}]


async def check_and_queue_season_review(*, now=None):
    chat_id = season_review_chat_id()
    if chat_id is None:
        return False

    now = now or datetime.now(timezone.utc)
    seasons = {now.year, (now - RECOVERY_WINDOW).year}
    for season in sorted(seasons):
        key = f"season-review:{season}"
        async with connection() as conn:
            if await (await conn.execute("SELECT 1 FROM telegram_delivery_batches WHERE event_key=?", (key,))).fetchone():
                continue
        closed = _closed_season(await get_season_schedule_short_async(season) or [], now)
        if closed is None:
            continue
        events, closes = closed
        final_round = max(events)
        classification = await get_race_results_async(season, final_round)
        if not classified_rows(classification):
            continue
        standings = await get_driver_standings_async(season, final_round)
        records = standings.to_dict("records") if standings is not None else []

        async with connection() as conn:
            await conn.execute("BEGIN")
            sections = await _vote_sections(conn, season, events, records, closes)
            sections += await _game_sections(conn, season, closes)
        await queue_actions(key, await _post_actions(season, sections), [(chat_id, "UTC")],
                            (closes + RECOVERY_WINDOW).timestamp())
        return True
    return False
