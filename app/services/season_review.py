"""One annual community post, delivered at Sunday noon in each recipient's time zone."""
import asyncio
import html
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram.types import (
    BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto,
    InputRichBlockParagraph, InputRichBlockPhoto,
    InputRichBlockSectionHeading, InputRichMessage,
)

from app.f1_data import get_driver_standings_async, get_race_results_async, get_season_schedule_short_async
from app.services.boosty_service import boosty_blog
from app.services.companion import delivery_allowed
from app.services.delivery_adapters import encode
from app.services.engagement import time_label
from app.services.error_alerts import report_error
from app.services.game_seasons import standings as game_standings
from app.services.prediction_service import EXACT_POINTS, expected_result_fields, prediction_standings
from app.services.classification import publishable_results
from app.services.telegram_outbox import connection, enqueue
from app.utils.localized_text import BOT_LANGUAGE, bot_locale, bot_text
from app.utils.season_review_card import render_season_review_card
from app.utils.voting_window import voting_closes_at

REVIEW_RECOVERY = timedelta(days=14)


def _review_day(finale):
    # Sunday of the week following the final race, including Saturday finales.
    day = date.fromisoformat(finale["date"]) if finale.get("date") else datetime.fromisoformat(
        finale["race_start_utc"].replace("Z", "+00:00")).date()
    return day + timedelta(days=13 - day.weekday())


def _local_noon(day, name):
    try:
        zone = ZoneInfo(name)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo("Europe/Moscow")
    return datetime.combine(day, time(12), zone).timestamp()


@dataclass
class Section:
    slug: str
    title: str
    subtitle: str
    rows: list[dict]
    subtitle_values: tuple[str, ...] = ()

    def localized(self):
        rows = self.rows
        if BOT_LANGUAGE.get() == "en" and self.slug in {"reaction", "reflex-endless"}:
            unit = " мс" if self.slug == "reaction" else " с"
            rows = [{**row, "value": row["value"].removesuffix(unit) + bot_text(unit)} for row in rows]
        return replace(self, title=bot_text(self.title), subtitle=bot_text(self.subtitle, *self.subtitle_values),
                       rows=rows)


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


def _review_cutoff(day):
    # UTC-12 is last to reach Sunday noon. Leave an hour for normal delivery.
    return datetime.combine(day, time.min, timezone.utc) + timedelta(hours=25)


def _closed_season(schedule, now):
    events = [event for event in schedule if not event.get("is_cancelled") and not event.get("is_testing")]
    if not events or any(not event.get("race_start_utc") for event in events):
        return None
    dates = [voting_closes_at(event) for event in events]
    if any(date is None for date in dates):
        return None
    closes = max(dates)
    if now < closes:
        return None
    rounds = {int(event["round"]): event for event in events}
    final_round = max(rounds, key=lambda number: voting_closes_at(rounds[number]))
    day = _review_day(rounds[final_round])
    midnight = datetime.combine(day, time.min, timezone.utc)
    # Prepare an hour before UTC+14 reaches noon. UTC-12 is last, at Monday 00:00 UTC.
    normal_end = _review_cutoff(day)
    if not midnight - timedelta(hours=3) <= now < normal_end + REVIEW_RECOVERY:
        return None
    # Leave time to drain a delayed batch even after the last local noon.
    return rounds, final_round, closes, day, max(normal_end, now + timedelta(days=1))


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
        "detail": str(row["votes"]),
        "value": f"{row['average']:.2f}/5", "score": row["average"],
    } for row in race_rows]
    drivers = [{
        "name": names.get(row["code"]) or row["code"],
        "detail": row["code"] if names.get(row["code"]) else "",
        "value": str(row["votes"]), "score": row["votes"],
    } for row in driver_rows]
    return [
        Section("stages", "Рейтинг этапов", "Средняя оценка гонки из 5", _ranking(races, lambda row: row["score"])),
        Section("drivers", "Рейтинг пилотов", "Голоса за пилота дня", _ranking(drivers, lambda row: row["score"])),
    ]


def _round_ranges(history):
    ranges = []
    for row in history:
        number = row["round"]
        if ranges and ranges[-1][1] + 1 == number:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in ranges)


async def _predictions(conn, season, events):
    board = await prediction_standings(conn, season)
    scored = [entry for entry in board["entries"] if entry["rounds_scored"]]
    rows = []
    for place, entry in enumerate(scored[:10], 1):
        history = entry["history"]
        rows.append({
            "place": place, "name": entry["display_name"], "value": str(entry["total_points"]),
            "detail": _round_ranges(history), "count": entry["rounds_scored"],
        })
    return Section("predictions", "Прогнозы", "Участников — {{0}}   /   Этапов — {{1}}", rows,
                   (str(len(scored)), str(len(events))))


async def _game_sections(conn, season, now):
    async def top(format_value, *, group="", limit=10, **variant):
        results = await game_standings(conn, season, snapshot=now, limit=limit, **variant)
        return [{"name": (r["display_name"] or "").strip() or "Пилот", "place": r["place"],
                 "detail": group, "value": format_value(r)} for r in results]

    sections = [Section("reaction", "Тест реакции", "Время реакции на старте",
                        await top(lambda r: f'{r["time_ms"]} мс'))]
    for mode, title, metric in (
        ("timed", "Максимум очков за 10 секунд", lambda r: str(r["score"])),
        ("endless", "Время на 10 попаданий", lambda r: f'{r["time_ms"] / 1000:.3f} с'),
    ):
        rows = []
        for difficulty, grid in (("easy", "3×3"), ("medium", "4×4"), ("hard", "5×5")):
            rows.extend(await top(metric, group=grid, limit=3, mode=mode, difficulty=difficulty))
        if rows:
            sections.append(Section(f"reflex-{mode}", "Reflex Grid", title, rows))

    for track_id, slug, label in (
        ("emerald-loop-v2", "emerald", "Лучшее время за три круга"),
        ("emerald-loop-v1", "emerald-legacy", "Три круга без столкновений · архив"),
    ):
        rows = await top(lambda r: time_label(r["time_ms"]), track_id=track_id)
        sections.append(Section(slug, "Emerald Loop", label, rows))
    return [section for section in sections if section.rows]


def _snapshot_label(season, now):
    if now.year > season:
        return bot_text("Итоговый зачёт за {{0}} год", str(season))
    return bot_text("На {{0}} в {{1}} UTC", now.strftime("%d.%m.%Y"), now.strftime("%H:%M"))


def _points(value):
    number = int(value)
    if BOT_LANGUAGE.get() == "en":
        return f"{value} point" if number == 1 else f"{value} points"
    ending = "очков"
    if not 11 <= number % 100 <= 14:
        if number % 10 == 1:
            ending = "очко"
        elif number % 10 in (2, 3, 4):
            ending = "очка"
    return f"{value} {ending}"


def _caption(section):
    if section.slug == "predictions":
        first = section.rows[0]
        return bot_text("Первое место в прогнозах — {{0}} · {{1}}.", first["name"], _points(first["value"]))
    if section.slug in {"drivers", "stages"}:
        leaders = [row for row in section.rows if row["place"] == 1][:3]
    elif section.slug.startswith("reflex"):
        leaders = [row for row in section.rows if row["place"] == 1]
    else:
        leaders = section.rows[:3]
    lines = []
    for row in leaders:
        label = row["detail"] if section.slug.startswith("reflex") else f'{row["place"]}.'
        value = _points(row["value"]) if section.slug == "reflex-timed" else row["value"]
        lines.append(f'{label} {row["name"]} · {value}')
    return "\n".join(lines)


async def _post_actions(season, sections, now, *, demo=False):
    title = bot_text("Итоги сезона {{0}}", str(season))
    intro = bot_text("Спасибо, что весь сезон пользовались TurboTears! "
             "Пока пилоты боролись за очки на трассе, у нас шла своя борьба за каждый угаданный подиум. "
             "А в межсезонье продолжаем играть.")
    blocks = [InputRichBlockSectionHeading(text=title, size=2), InputRichBlockParagraph(text=intro)]
    album = []
    group = None
    for section in sections:
        if not section.rows:
            continue
        section = section.localized()
        category = ("Итоги прогнозов" if section.slug == "predictions" else
                    "Ваш выбор" if section.slug in {"drivers", "stages"} else "Итоги игр")
        note = ""
        if group != category:
            group = category
            title_suffix = bot_text(" · топ-10") if section.slug == "predictions" and len(section.rows) == 10 else ""
            blocks.append(InputRichBlockSectionHeading(text=bot_text(group) + title_suffix, size=3))
            if group == "Итоги игр":
                note = _snapshot_label(season, now)
                if now.year == season:
                    note = bot_text(
                        "Результаты на {{0}} в {{1}} UTC. До конца 31 декабря ещё можно улучшить результат. "
                        "1 января в 00:00 UTC начнётся сезон {{2}}, а этот останется в архиве.",
                        now.strftime("%d.%m.%Y"), now.strftime("%H:%M"), str(season + 1),
                    )
                blocks.append(InputRichBlockParagraph(text=note))
        heading = section.title
        if section.slug.startswith(("reflex", "emerald")):
            heading += " · " + section.subtitle
        if section.slug != "predictions":
            blocks.append(InputRichBlockSectionHeading(text=heading, size=4))
        artwork = await asyncio.to_thread(
            render_season_review_card, season, section.title, section.subtitle, section.rows,
            slug=section.slug, stamp=_snapshot_label(season, now) if group == "Итоги игр" else "", demo=demo)
        photo = BufferedInputFile(artwork, filename=f"{season}-{section.slug}.png")
        caption = _caption(section)
        blocks.extend([
            InputRichBlockPhoto(photo=InputMediaPhoto(media=photo, parse_mode=None, show_caption_above_media=False)),
            InputRichBlockParagraph(text=caption),
        ])
        album_text = f"<b>{html.escape(heading)}</b>\n" + html.escape(caption)
        if note:
            album_text += "\n\n" + note
        if not album:
            album_text = f"<b>{title}</b>\n\n{intro}\n\n" + album_text
        album.append(InputMediaPhoto(media=photo, caption=album_text, parse_mode="HTML", show_caption_above_media=False))
    if not album:
        return []
    thanks = bot_text("Спасибо, что поддерживали TurboTears весь сезон! "
              "С вашей помощью я продолжу развивать приложение дальше.")
    blocks.append(InputRichBlockParagraph(text=thanks))
    support = InlineKeyboardButton(text=bot_text("Поддержать"), url=f"https://boosty.to/{boosty_blog()}")
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[support]])
    last_caption = f"{album[-1].caption}\n\n{thanks}"
    if len(album) > 1:
        # Albums have no reply markup. Keep the link in the final caption.
        last_caption += f'\n<a href="{support.url}">{support.text}</a>'
        album[-1] = album[-1].model_copy(update={"caption": last_caption})
        fallback = {"method": "send_media_group", "kwargs": {"media": album}}
    else:
        fallback = {"method": "send_photo", "kwargs": {
            "photo": album[0].media, "caption": last_caption, "parse_mode": "HTML", "reply_markup": keyboard,
        }}
    return [{"method": "send_rich_message", "kwargs": encode({
        "rich_message": InputRichMessage(blocks=blocks).model_dump(exclude_none=True),
        "reply_markup": keyboard,
        "_fallback_text": intro, "_fallback_actions": [fallback],
    })}]


async def _predictions_final(conn, season, events):
    """Only scored rounds with participants contribute to the annual leaderboard."""
    slots = ", ".join("?" for _ in events)
    rows = await (await conn.execute(f"""
        SELECT scored.round AS stage, scored.pending, scored.low, scored.high, actual.*
        FROM (
            SELECT round, COUNT(*) FILTER (WHERE points IS NULL OR max_points IS NULL) AS pending,
                   MIN(max_points) AS low, MAX(max_points) AS high
            FROM race_predictions WHERE season=? AND round IN ({slots}) GROUP BY round
        ) scored LEFT JOIN prediction_round_results actual
            ON actual.season=? AND actual.round=scored.round
    """, (season, *events, season))).fetchall()
    for row in rows:
        fields = expected_result_fields(events[row["stage"]])
        if row["pending"] or any(row[field] in (None, "") for field in fields):
            return False
        # A confirmed "no safety car" is 0. Check totals too, so a partially
        # applied correction cannot freeze the standings at the previous score.
        if not (row["low"] == row["high"] == row["max_points"] == sum(EXACT_POINTS[field] for field in fields)):
            return False
    return True


async def check_and_queue_season_review(*, now=None, bot=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    seasons = {now.year, (now - timedelta(days=15) - REVIEW_RECOVERY).year}
    for season in sorted(seasons):
        # The legacy channel-only season-review:* keys remain isolated in the outbox.
        key = f"season-summary:{season}"
        async with connection() as conn:
            if await (await conn.execute("SELECT 1 FROM telegram_delivery_batches WHERE event_key=?", (key,))).fetchone():
                continue
        closed = _closed_season(await get_season_schedule_short_async(season) or [], now)
        if closed is None:
            continue
        events, final_round, closes, day, expires = closed
        if datetime.fromisoformat(events[final_round]["race_start_utc"]).year != season:
            continue
        async with connection() as conn:
            audience = await (await conn.execute("""
                SELECT telegram_id, timezone, notification_channel, notification_topics
                FROM users WHERE telegram_id > 0 AND archived_at IS NULL
            """)).fetchall()
            recipients = [(user["telegram_id"], user["timezone"]) for user in audience
                          if await delivery_allowed(conn, user, key, "telegram")]
        if not recipients:
            continue
        deadlines = {uid: _local_noon(day, zone) for uid, zone in recipients}
        retry_until = _review_cutoff(day) + REVIEW_RECOVERY

        async def delayed(reason):
            if now.timestamp() >= min(deadlines.values()):
                await report_error(
                    RuntimeError(f"Итоги сезона {season} задерживаются. {reason} "
                                 f"Повторная проверка каждые 15 минут до {retry_until:%d.%m.%Y %H:%M} UTC."),
                    source=f"season-review.{season}", priority="medium", bot=bot, once=True,
                )

        try:
            classification = await get_race_results_async(season, final_round)
            if not publishable_results(classification):
                await delayed("Нет подтверждённого протокола финальной гонки.")
                continue
            standings = await get_driver_standings_async(season, final_round)
        except Exception:
            await delayed("Не удалось загрузить результаты финала или таблицу пилотов.")
            raise
        records = standings.to_dict("records") if standings is not None else []
        async with connection() as conn:
            await conn.execute("BEGIN")
            ready = await _predictions_final(conn, season, events)
            if ready:
                sections = [await _predictions(conn, season, events)]
                sections += await _game_sections(conn, season, now)
                sections += await _vote_sections(conn, season, events, records, closes)
        if not ready:
            await delayed("Проверьте недостающие факты гонок и пересчёт баллов прогнозов.")
            continue
        # Freeze both languages in the same batch. A language change before
        # local noon should not require a second snapshot or another send.
        with bot_locale("ru"):
            actions = await _post_actions(season, sections, now)
        if not actions:
            continue
        with bot_locale("en"):
            english_actions = await _post_actions(season, sections, now)
        # Past deadlines are immediately eligible on late startup. Persist future
        # deadlines with the audience so even a restart cannot send them early.
        await enqueue(key, "", None, recipients, expires.timestamp(),
                      payload={"actions": actions, "english_actions": english_actions}, send_at=deadlines)
        return True
    return False
