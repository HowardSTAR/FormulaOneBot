import asyncio
import html
import json
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from app.db import db, was_reminder_sent

from app.f1_data import (
    get_quali_for_round_async,
    get_race_results_async,
    get_season_schedule_short_async,
    get_sprint_quali_results_async,
    get_sprint_results_async,
)
from app.services.classification import publishable_results
from app.services.prediction_service import (
    PREDICTION_CLOSING_LEAD,
    PREDICTION_FIELDS,
    apply_race_facts,
    build_actual_answers,
    expected_result_fields as _expected_result_fields,
    get_notification_state,
    get_prediction_window,
    sprint_prediction_deadline,
    race_day_prediction_exception,
    get_stage_top,
    mark_notification_state,
    parse_utc,
    score_prediction_round,
)
from app.services.prediction_race_facts import get_prediction_race_facts
from app.services.telegram_outbox import enqueue, drain
from app.utils.notifications import (
    FINISHED_STATUSES, get_users_with_settings, publishable_qualifying_results, race_results_ready,
)
from app.utils.mini_app_links import mini_app_button, with_prediction_chat
from app.utils.localized_text import BOT_LANGUAGE, bot_locale, bot_text
from app.utils.telegram_presentation import personal_buttons
from app.utils.time_tools import telegram_time
from app.services.web_notifications import publish_safely as publish_web


logger = logging.getLogger(__name__)
RESULT_RECOVERY_WINDOW = timedelta(days=7)


async def _resume_prediction_results(season: int, round_num: int, *, recoverable: bool) -> bool | None:
    """Return None for a new broadcast, otherwise whether both channels are accounted for."""
    if not db.conn:
        await db.connect()
    async with db.conn.execute(
        """SELECT b.event_key,b.created,b.text,p.payload,w.event_key AS web_key,
                  EXISTS(SELECT 1 FROM web_notification_members WHERE joined_at<=b.created) AS audience
           FROM telegram_delivery_batches b
           LEFT JOIN delivery_payloads p ON p.event_key=b.event_key
           LEFT JOIN web_notification_events w ON w.event_key=replace(b.event_key,'prediction:','prediction-')
           WHERE b.event_key IN (?, ?) OR b.event_key LIKE ?
           ORDER BY b.created DESC LIMIT 1""",
        (f"prediction:results:{season}:{round_num}",
         f"prediction:results-updated:{season}:{round_num}",
         f"prediction:results-manual:{season}:{round_num}:%"),
    ) as cursor:
        batch = await cursor.fetchone()
    if not batch:
        return None
    # Manual broadcasts already commit both channels in one transaction.
    if (not recoverable or batch["web_key"] or not batch["audience"]
            or batch["event_key"].startswith("prediction:results-manual:")):
        return True

    # Reuse the frozen standings and translations, even if the API or scores changed.
    def content(text):
        title = text.partition("\n")[0].removeprefix("🏆 <b>").removesuffix("</b>")
        return title, text

    english = json.loads(batch["payload"] or "{}").get("english_text")
    return await publish_web(
        batch["event_key"].replace("prediction:", "prediction-", 1), *content(batch["text"]),
        "/predictions?tab=leaderboard", english=content(english) if english else None,
        published_at=batch["created"],
    )


async def _saved_prediction_score(season: int, round_num: int) -> dict | None:
    """Recover delivery from saved totals, including manually verified facts."""
    if not db.conn:
        await db.connect()
    async with db.conn.execute(
        "SELECT * FROM prediction_round_results WHERE season=? AND round=? "
        "AND NOT EXISTS (SELECT 1 FROM race_predictions WHERE season=? AND round=? "
        "AND (points IS NULL OR max_points IS NULL))",
        (season, round_num, season, round_num),
    ) as cursor:
        saved = await cursor.fetchone()
    if saved is None:
        return None
    async with db.conn.execute(
        "SELECT COUNT(*) FROM race_predictions WHERE season=? AND round=?",
        (season, round_num),
    ) as cursor:
        scored = (await cursor.fetchone())[0]
    return {"available_fields": [field for field in PREDICTION_FIELDS if saved[field] is not None],
            "max_points": saved["max_points"], "scored": scored}


def _prediction_key(kind, season, round_num, *, sprint=False, revision=0):
    key = f"prediction:{kind}:{season}:{round_num}"
    if sprint:
        key += ":sprint"
    return key + (f":v{revision}" if revision else "")


async def _queue_prediction(bot, event, kind, text, keyboard, users, *, english, revision=0, sprint=False):
    now = datetime.now(timezone.utc)
    _, deadline = get_prediction_window(event)
    if sprint:
        deadline = sprint_prediction_deadline(event)
    expires = deadline or now + timedelta(hours=2 if kind == 'closing' else 24)
    if kind in {'results', 'results-updated'}:
        expires = now + timedelta(days=7)
    key = _prediction_key(kind, event.get('season', now.year), event['round'], sprint=sprint, revision=revision)
    await enqueue(key, text, keyboard, users, expires.timestamp(), english=english)
    # The separate worker will finish queued recipients after a restart/failure.
    await drain(bot, event_key=key)
    return len(users)


def _prediction_opened_message(event):
    from app.services.championship import notification_text
    sprint_line = (
        bot_text("\nСтавки на спринт-поул и победителя спринта принимаются до старта спринт-квалификации.")
        if event.get("sprint_quali_start_utc") and event.get("sprint_qualifying_status") != "cancelled"
        else ""
    )
    name = html.escape(event.get("event_name") or bot_text("Гран-при"))
    text = bot_text(
        "🔮 <b>Открыт приём прогнозов</b>\n\n🏁 {{0}}\n"
        "Укажите поул, первую пятёрку, лучший круг, первый сход и машину безопасности.",
        name,
    ) + sprint_line + "\n\n"
    text += bot_text("⏳ Для этого этапа действует особый срок приёма прогнозов.") if race_day_prediction_exception(event) else bot_text(
        "⏳ Прогноз на гонку закроется в момент старта квалификации Гран-при.")
    _, deadline = get_prediction_window(event)
    if deadline:
        text += bot_text("\nЗакрытие: ") + telegram_time(deadline)
    return text + notification_text(event.get('championship') or {}, language=BOT_LANGUAGE.get())


async def _send_prediction_opened(bot: Bot, event: dict, users: list[tuple], *, schedule=None, revision=0) -> int | None:
    from app.services.championship import enrich_event
    event = await enrich_event(event, event.get('season') or datetime.now(timezone.utc).year, phase='weekend', schedule=schedule)
    with bot_locale("ru"):
        text = _prediction_opened_message(event)
        keyboard = await mini_app_button(bot, bot_text("🔮 Сделать прогноз"), "/predictions", tab="form")
    with bot_locale("en"):
        english = (_prediction_opened_message(event),
                   await mini_app_button(bot, bot_text("🔮 Сделать прогноз"), "/predictions", tab="form"))
    keyboard = with_prediction_chat(keyboard, event["season"], event["round"])
    english = (english[0], with_prediction_chat(english[1], event["season"], event["round"], True))
    _, deadline = get_prediction_window(event)
    key = _prediction_key("open", event["season"], event["round"], revision=revision)
    stored = await publish_web(
        key.replace("prediction:", "prediction-", 1), "Открыт приём прогнозов",
        text, "/predictions?tab=form", english=("Predictions are open", english[0]),
        expires=deadline.timestamp() if deadline else None,
    )
    queued = await _queue_prediction(bot, event, 'open', text, keyboard, users, english=english, revision=revision)
    # Retry a failed web write on the next poll. The Telegram key is idempotent.
    return queued if stored else None


def prediction_results_message(
    event: dict,
    top: list[dict],
    *,
    provisional: bool = False,
    verified_update: bool = False,
) -> tuple[str, str]:
    if top:
        medals = ("🥇", "🥈", "🥉")
        lines = [
            f"{medals[index]} <b>{html.escape(str(item['display_name']))}</b> — "
            f"{item['points']}/{item['max_points']}"
            for index, item in enumerate(top[:3])
        ]
    else:
        lines = [bot_text("В этом этапе не было отправленных прогнозов.")]
    title = (
        bot_text("Обновлённые итоги прогнозов этапа") if verified_update
        else bot_text("Предварительные итоги прогнозов этапа") if provisional
        else bot_text("Итоги прогнозов этапа")
    )
    text = (
        f"🏆 <b>{title}</b>\n\n"
        + f"🏁 {html.escape(str(event.get('event_name') or bot_text('Гран-при')))}\n\n"
        + "\n".join(lines)
        + (bot_text("\n\nЧасть фактов гонки ещё не подтверждена. Баллы и места могут измениться после проверки.") if provisional else "")
        + (bot_text("\n\nДополнительные факты гонки проверены, баллы пересчитаны с сохранением прежних начислений.") if verified_update else "")
        + bot_text("\n\nОткройте общую таблицу прогнозов по кнопке ниже.")
    )
    return title, text


async def _send_prediction_results(
    bot: Bot,
    event: dict,
    top: list[dict],
    users: list[tuple],
    *,
    provisional: bool = False,
    verified_update: bool = False,
) -> int | None:
    async def message(language):
        with bot_locale(language):
            keyboard = await mini_app_button(bot, bot_text("🏆 Таблица прогнозов"), "/predictions", tab="leaderboard")
            keyboard = personal_buttons(int(event.get('season') or datetime.now(timezone.utc).year), int(event['round']), keyboard)
            title, text = prediction_results_message(event, top, provisional=provisional, verified_update=verified_update)
            return title, text, keyboard

    title, text, keyboard = await message("ru")
    english_title, english_text, english_keyboard = await message("en")
    web_key = "prediction-results-updated" if verified_update else "prediction-results"
    stored = await publish_web(f"{web_key}:{event.get('season')}:{event.get('round')}", title, text,
                               "/predictions?tab=leaderboard", english=(english_title, english_text))
    queued = await _queue_prediction(bot, event, 'results-updated' if verified_update else 'results', text, keyboard, users,
                                     english=(english_text, english_keyboard))
    return queued if stored else None


async def queue_verified_result_update(season: int, round_num: int, event_name: str) -> int:
    """Explicit admin action: persist one idempotent follow-up; worker delivers it."""
    top = await get_stage_top(season, round_num)
    if not top:
        raise ValueError("Для этого этапа нет рассчитанных прогнозов.")
    users = await get_users_with_settings(notifications_only=True)
    queued = await _send_prediction_results(
        None, {"season": season, "round": round_num, "event_name": event_name},
        top, users, verified_update=True,
    )
    return len(users) if queued is None else queued


async def _send_prediction_closing(bot: Bot, event: dict, users: list[tuple], *, snapshot=None, sprint=False) -> bool:
    season, round_num = event['season'], int(event['round'])
    _, deadline = get_prediction_window(event)
    if sprint:
        deadline = sprint_prediction_deadline(event)
        if deadline is None:
            return False

    async def message(language):
        with bot_locale(language):
            english = language == "en"
            event_name = html.escape(event.get("event_name") or bot_text("Гран-при"))
            label = "Save your prediction" if english else "Сохраните прогноз"
            if sprint:
                label = "Save your sprint predictions" if english else "Сохраните прогнозы на спринт"
            text = f"<b>{event_name} · {label}</b>"
            if deadline:
                deadline_label = "Closes" if english else "Приём закроется"
                text += f"\n{deadline_label} {telegram_time(deadline)}"
                if sprint:
                    text += ("\nRace predictions stay open." if english else "\nПрогноз на гонку можно будет изменить позже.")
            web = await mini_app_button(bot, "Make a prediction" if english else "Сделать прогноз", "/predictions", tab="form")
            return text, with_prediction_chat(web, season, round_num, english)

    text, keyboard = await message("ru")
    english = await message("en")
    from app.services.schedule_changes import reminder_key
    from app.services.session_alerts import closing_key, forecast_kind
    minutes = int(PREDICTION_CLOSING_LEAD.total_seconds() / 60)
    kind = "sprint_quali" if sprint else "quali"
    revision = snapshot["revision"] if snapshot else 0
    merge_session = None
    if deadline and parse_utc(event.get(f"{kind}_start_utc")) == deadline and forecast_kind(event, deadline, kind, minutes):
        merge_session = (event, kind, minutes, reminder_key(season, round_num, kind, minutes, snapshot))
    key = closing_key(season, round_num, kind) + (f":v{revision}" if revision else "")
    stored = await publish_web(key, "Прогнозы на спринт" if sprint else "Дедлайн прогнозов", text, "/predictions?tab=form",
                               expires=deadline.timestamp() if deadline else None, merge_session=merge_session,
                               english=("Sprint predictions" if sprint else "Prediction deadline", english[0]))
    remaining = []
    for telegram_id, tz, *_ in users:
        if not sprint and await was_reminder_sent(telegram_id, season, round_num, False, 21000):
            continue
        remaining.append((telegram_id, tz))
    await _queue_prediction(bot, event, 'closing', text, keyboard, remaining, english=english, revision=revision, sprint=sprint)
    return stored


async def check_and_notify_predictions(bot: Bot, *, not_before: datetime | None = None) -> None:
    """Invites at FP1 and scores the stage after race results become ready."""
    now = datetime.now(timezone.utc)
    season = now.year
    schedule = await get_season_schedule_short_async(season) or []
    if not schedule:
        return
    notification_users = await get_users_with_settings(notifications_only=True)
    from app.services.schedule_changes import observe
    from app.services.telegram_outbox import connection
    snapshots = await observe(season, schedule, now) if db.conn else {}

    for event in schedule:
        if event.get("is_cancelled") or event.get("is_postponed") or event.get("is_testing") or not event.get("round"):
            continue
        round_num = int(event["round"])
        state = await get_notification_state(season, round_num)
        opens_at, deadline = get_prediction_window(event)
        race_at = parse_utc(event.get("race_start_utc"))
        cutoff_kind = "race" if race_day_prediction_exception(event) else "quali"
        main_snapshot = snapshots.get((round_num, cutoff_kind))

        # The sprint uses its own durable batch, never the main closing_sent flag.
        sprint_deadline = sprint_prediction_deadline(event)
        for sprint, cutoff in ((True, sprint_deadline), (False, deadline)):
            if not opens_at or not cutoff:
                continue
            due = cutoff - PREDICTION_CLOSING_LEAD
            if not opens_at <= due <= now:
                continue
            snapshot = snapshots.get((round_num, "sprint_quali")) if sprint else main_snapshot
            if snapshot and snapshot["cancelled"]:
                continue
            revision = snapshot["revision"] if snapshot else 0
            if now >= min(cutoff, due + timedelta(minutes=5)):
                if not sprint and not state.get("closing_sent"):
                    await mark_notification_state(season, round_num, "closing_sent")
                continue
            if sprint or revision:
                key = _prediction_key("closing", season, round_num, sprint=sprint, revision=revision)
                async with connection() as conn:
                    queued = await (await conn.execute(
                        """SELECT 1 FROM telegram_delivery_batches b WHERE b.event_key=?
                           AND (EXISTS (SELECT 1 FROM web_notification_events WHERE event_key=?)
                                OR NOT EXISTS (SELECT 1 FROM web_notification_members WHERE joined_at<=b.created))""",
                        (key, key.replace("prediction:", "prediction-", 1)),
                    )).fetchone()
                if queued:
                    continue
            elif state.get("closing_sent"):
                continue
            if not state["opened_sent"]:
                await mark_notification_state(season, round_num, "opened_sent")
                state["opened_sent"] = True
            options = {"snapshot": snapshot} if snapshot else {}
            if sprint:
                options["sprint"] = True
            queued = await _send_prediction_closing(bot, {**event, "season": season}, notification_users, **options)
            if queued and not sprint:
                await mark_notification_state(season, round_num, "closing_sent")

        closing_at = deadline - PREDICTION_CLOSING_LEAD if deadline else None
        if (not state["opened_sent"] and opens_at and deadline and opens_at <= now < deadline
                and not (main_snapshot and main_snapshot["cancelled"])):
            logger.info(
                "[Notification Trigger] event=prediction_window_open season=%s round=%s opens_at=%s",
                season,
                round_num,
                opens_at.isoformat(),
            )
            skipped_open = closing_at is not None and opens_at <= closing_at <= now
            sent = 0 if skipped_open else await _send_prediction_opened(
                bot, {**event, "season": season}, notification_users, schedule=schedule,
                revision=main_snapshot["revision"] if main_snapshot else 0,
            )
            # The flag prevents re-enqueueing. Individual delivery is in the outbox.
            if sent is not None and (skipped_open or sent or not notification_users):
                await mark_notification_state(season, round_num, "opened_sent")
            logger.info(
                "[Delivery Queued] event=prediction_window_open season=%s round=%s queued=%s",
                season,
                round_num,
                sent,
            )

        if not race_at or now < race_at + timedelta(hours=3) or not race_results_ready(event, now):
            continue
        recoverable = now - race_at <= RESULT_RECOVERY_WINDOW
        if state["results_sent"] and not recoverable:
            continue
        resumed = await _resume_prediction_results(season, round_num, recoverable=recoverable)
        if resumed is not None:
            if resumed and not state["results_sent"]:
                await mark_notification_state(season, round_num, "results_sent")
            continue
        if state["results_sent"]:
            logger.info("Recovering prediction results without a queued broadcast for %s/%s",
                        season, round_num)

        score_info = await _saved_prediction_score(season, round_num)
        expected = _expected_result_fields(event)
        if score_info is None:
            if any(field in expected and status and status not in FINISHED_STATUSES
                   for field, status in (
                       ("pole_driver", str(event.get("qualifying_status") or "").strip().lower()),
                       ("sprint_pole_driver", str(event.get("sprint_qualifying_status") or "").strip().lower()),
                       ("sprint_winner_driver", str(event.get("sprint_status") or "").strip().lower()),
                   )):
                continue
            try:
                race_results, quali_payload, sprint_quali_results, sprint_results = await asyncio.gather(
                    get_race_results_async(season, round_num),
                    get_quali_for_round_async(season, round_num)
                    if "pole_driver" in expected
                    else asyncio.sleep(0, result=[]),
                    get_sprint_quali_results_async(season, round_num)
                    if "sprint_pole_driver" in expected
                    else asyncio.sleep(0, result=[]),
                    get_sprint_results_async(season, round_num)
                    if "sprint_winner_driver" in expected
                    else asyncio.sleep(0, result=None),
                )
            except Exception:
                logger.exception("Prediction result data failed for %s/%s", season, round_num)
                continue
            if not publishable_results(race_results):
                continue
            if 'sprint_winner_driver' in expected and not publishable_results(sprint_results):
                continue
            qualifying_results = []
            if "pole_driver" in expected:
                if not isinstance(quali_payload, tuple) or len(quali_payload) != 2 or quali_payload[0] != round_num:
                    continue
                qualifying_results = quali_payload[1]
                if not publishable_qualifying_results(qualifying_results):
                    continue
            if "sprint_pole_driver" in expected and not publishable_qualifying_results(sprint_quali_results):
                continue
            answers = build_actual_answers(
                race_results,
                qualifying_results or [],
                sprint_qualifying_results=sprint_quali_results or [],
                sprint_results=sprint_results,
            )
            required = expected - {"fastest_lap_driver", "first_retirement_driver", "safety_car"}
            if any(not answers.get(field) for field in required):
                # Leave the round open for the next poll. Scoring also settles rewards.
                continue
            apply_race_facts(answers, await get_prediction_race_facts(season, round_num))
            score_info = await score_prediction_round(
                season,
                round_num,
                str(event.get("event_name") or "Гран-при"),
                answers,
            )
        top = await get_stage_top(season, round_num)
        provisional = not expected.issubset(set(score_info.get("available_fields") or []))
        # Recover recent unsent results after restarts, while suppressing old backlog.
        skipped_result = (not_before is not None and race_at + timedelta(hours=3) < not_before
                          and not recoverable)
        sent = 0 if skipped_result else await _send_prediction_results(
            bot, {**event, "season": season}, top, notification_users, provisional=provisional,
        )
        if sent is not None and (skipped_result or sent or not notification_users):
            await mark_notification_state(season, round_num, "results_sent")
        logger.info(
            "Prediction results %s/%s: scored=%s max=%s queued=%s",
            season,
            round_num,
            score_info["scored"],
            score_info["max_points"],
            sent,
        )
