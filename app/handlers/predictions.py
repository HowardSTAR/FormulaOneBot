"""Private, stage-bound prediction dialog. Only the review button can spend coins."""

import json
import secrets
from copy import deepcopy
from datetime import UTC, datetime

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from fastapi import HTTPException

from app.db import db, get_or_create_user
from app.services import prediction_bets as bets
from app.services import prediction_service as service
from app.services.championship import get_championship_context
from app.services.hub import one
from app.utils.localized_text import BOT_LANGUAGE, bot_text
from app.utils.safe_send import safe_answer_callback

router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")
FIELDS = (
    *service.SPRINT_FIELDS,
    *service.PLACEMENT_FIELDS,
    "pole_driver",
    "fastest_lap_driver",
    "first_retirement_driver",
    "safety_car",
)
LABELS = {r["key"]: r["label"] for r in service.PREDICTION_SCORING_RULES}
LABELS.update(contest="Победитель конкурса", drivers="Чемпион мира", constructors="Кубок конструкторов")


class Dialog(StatesGroup):
    name = State()
    amount = State()
    choosing = State()


def tr(ru, en):
    return en if BOT_LANGUAGE.get() == "en" else ru


def multiplier(value):
    return f" ×{value / 100:.2f}" if value else ""


def label(field):
    return bot_text(LABELS[field])


def title(d, field, choice):
    if field == "contest":
        return next(
            (p["name"] for p in d["book"]["participants"] if p["id"] == choice),
            d["book"]["saved"].get(field, {}).get("name") or "—",
        )
    if field == "safety_car":
        return bot_text("Да" if choice == "1" else "Нет")
    return d["drivers"].get(choice, choice)


def selected(d, field):
    if field == "contest":
        return (d["book"]["saved"].get(field) or d["bets"].get(field) or {}).get("choice")
    v = d["picks"].get(field)
    return str(int(v)) if isinstance(v, bool) else v


def quote(d, field, code):
    if field == "contest":
        return next((r["odds"] for r in d["book"]["participants"] if r["id"] == code), None)
    return d["book"]["prices"].get(field, {}).get(code)


def required(d):
    return [k for k in FIELDS if k not in service.SPRINT_FIELDS or d["sprint"]]


def missing(d):
    for k in required(d):
        if not selected(d, k):
            return k
    for kind in ("drivers", "constructors"):
        if d["titles"].get(kind) and not d["answers"].get(kind):
            return kind
    return None


def summary(d):
    lines = [d["event"]]
    for k in (*FIELDS, "contest"):
        code = selected(d, k)
        if not code:
            continue
        fixed = d["book"]["saved"].get(k)
        offer = fixed or d["bets"].get(k)
        text = f"{label(k)} · {title(d, k, code)}"
        if offer:
            text += f" · {offer['stake']} TT{multiplier(offer['odds'])}"
            if fixed:
                if fixed["status"] == "pending":
                    text += " ✓"
                else:
                    status = {
                        "won": tr("Выигрыш", "Won"),
                        "lost": tr("Не сыграла", "Lost"),
                        "refund": tr("Возврат", "Refunded"),
                    }
                    text += f" · {status[fixed['status']]} · {fixed['paid']} TT"
            else:
                text += f" → {offer['stake'] * offer['odds'] // 100} TT"
        lines.append(text)
    for k, answer in d["answers"].items():
        if k in ("drivers", "constructors"):
            lines.append(f"{label(k)} · {answer['name']} · " + bot_text("Да" if answer["yes"] else "Нет"))
    if d["bets"]:
        total = sum(v["stake"] for v in d["bets"].values())
        maximum = sum(v["stake"] * v["odds"] // 100 for v in d["bets"].values())
        lines += [
            "",
            tr("Новые ставки", "New bets") + f" · {total} TT Coins",
            tr("Выплата до", "Payout up to") + f" {maximum} TT Coins",
            tr(
                "Только точные попадания. Выплата включает ставку. После подтверждения выбор фиксируется.",
                "Exact hits only. Payout includes the stake. Confirmed picks with bets are locked.",
            ),
        ]
    if "contest" in d["bets"] or (
        "contest" in d["book"]["saved"] and not d["book"]["saved"]["contest"]["locked"]
    ):
        lines.append(
            tr(
                "Коэффициент конкурса предварительный до закрытия приёма.",
                "Contest odds are provisional until predictions close.",
            )
        )
    return "\n".join(lines)


def screen(d, view, field=None, page=0):
    book = d["book"]
    actions, rows = [], []

    def add(text, *action, primary=False):
        actions.append(action)
        rows.append(
            [
                InlineKeyboardButton(
                    text=text,
                    callback_data=f"pick:{d['token']}:{len(actions) - 1}",
                    style="primary" if primary else None,
                )
            ]
        )

    text = d["event"]
    if view == "review":
        text = summary(d)
        if not missing(d):
            total = sum(v["stake"] for v in d["bets"].values())
            add(
                tr("Подтвердить", "Confirm") + (f" · {total} TT Coins" if total else ""),
                "submit",
                primary=True,
            )
        if d["bets"]:
            add(tr("Убрать новые ставки", "Remove new bets"), "clear")
    elif view == "menu":
        if book.get("active"):
            text += "\n" + tr("Баланс", "Balance") + f" · {book['balance']} TT Coins"
            text += "\n" + tr("Лимит на этап", "Round limit") + f" · {book['per_round']} TT Coins"
            if not book["prices"] and any(k != "contest" for k in book["markets"]):
                text += "\n" + tr(
                    "Коэффициенты пилотов пока недоступны.", "Driver odds are not available yet."
                )
        if "contest" in book["saved"]:
            accepted = book["saved"]["contest"]
            text += f"\n✓ {label('contest')} · {title(d, 'contest', accepted['choice'])} · {accepted['stake']} TT{multiplier(accepted['odds'])}"
            if not accepted["locked"]:
                text += tr(" (предварительно)", " (provisional)")
        if not missing(d):
            add(tr("Проверить прогноз", "Review prediction"), "review", primary=True)
        for k in required(d):
            code = selected(d, k)
            fixed = book["saved"].get(k)
            if fixed:
                text += (
                    f"\n✓ {label(k)} · {title(d, k, code)} · {fixed['stake']} TT{multiplier(fixed['odds'])}"
                )
            else:
                add(
                    label(k) + (" · " + title(d, k, code) + multiplier(quote(d, k, code)) if code else " +"),
                    "pick",
                    k,
                )
        for k in ("drivers", "constructors"):
            if d["titles"].get(k):
                add(label(k) + (" ✓" if k in d["answers"] else " +"), "pick", k)
        if book.get("participants") and "contest" not in book["saved"]:
            add(label("contest") + (" ✓" if "contest" in d["bets"] else " +"), "pick", "contest")
        if book.get("active"):
            add(tr("Обновить коэффициенты", "Refresh odds"), "refresh")
        add(tr("Закрыть черновик", "Close draft"), "close")
    elif view == "pick":
        text += "\n" + label(field)
        if field in ("drivers", "constructors"):
            for c in d["titles"][field]:
                for yes in (True, False):
                    add(c["name"] + " · " + bot_text("Да" if yes else "Нет"), "answer", field, c, yes)
        else:
            codes = list(d["drivers"])
            if field == "safety_car":
                codes = ["1", "0"]
            elif field == "contest":
                codes = [p["id"] for p in book["participants"]]
                text += "\n" + tr(
                    "Кто выиграет этап по очкам? Коэффициент уточнится при закрытии.",
                    "Who scores the most points? Odds are set at closing.",
                )
            elif field in service.PLACEMENT_FIELDS:
                codes = [
                    c
                    for c in codes
                    if all(k == field or d["picks"].get(k) != c for k in service.PLACEMENT_FIELDS)
                ]
            for c in codes[page * 7 : page * 7 + 7]:
                mark = "✓ " if selected(d, field) == c else ""
                add(mark + title(d, field, c) + multiplier(quote(d, field, c)), "choose", field, c)
            if page:
                add(bot_text("Назад"), "pick", field, page - 1)
            if len(codes) > page * 7 + 7:
                add(bot_text("Далее"), "pick", field, page + 1)
            if field == "contest" and field in d["bets"]:
                add(tr("Убрать ставку", "Remove bet"), "remove", field)
    elif view == "amount":
        code = d["choice"]
        odds = quote(d, field, code)
        left = available(d, field)
        text += f"\n{label(field)} · {title(d, field, code)}{multiplier(odds)}\n"
        text += tr("Доступно", "Available") + f" · {max(0, left)} TT Coins"
        if left < book["minimum"]:
            text += "\n" + tr(
                "Недостаточно TT Coins или исчерпан лимит.", "Insufficient coins or limit reached."
            )
        else:
            text += "\n" + tr("Минимум", "Minimum") + f" · {book['minimum']} TT Coins"
        for n in sorted({book["minimum"], 5, 10, 20, 50, left}):
            if book["minimum"] <= n <= left:
                add(f"{n} TT → {n * odds // 100} TT", "stake", field, n)
        if left >= book["minimum"]:
            text += "\n" + tr("Или отправьте сумму сообщением.", "Or send a custom amount as a message.")
        if field != "contest":
            add(tr("Без ставки", "No bet"), "stake", field, 0)
        add(bot_text("Назад"), "pick", field)
    if view != "menu":
        add(tr("Все позиции", "All picks"), "menu")
    d["actions"] = actions
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def available(d, field):
    book = d["book"]
    spent = sum(v["stake"] for v in book["saved"].values())
    other = sum(v["stake"] for k, v in d["bets"].items() if k != field)
    return min(book["maximum"], book["balance"] - other, book["per_round"] - spent - other)


async def render(message, state, d, view="menu", field=None, page=0, *, edit=True):
    d["token"] = secrets.token_hex(5)
    d["field"] = field
    text, keys = screen(d, view, field, page)
    await state.set_state(Dialog.amount if view == "amount" else Dialog.choosing)
    await state.set_data(d)
    send = message.edit_text if edit else message.answer
    await send(text, reply_markup=keys, parse_mode=None)


async def begin(message, state, stage=None):
    await state.clear()
    uid = await get_or_create_user(message.chat.id)
    ctx = await service.get_prediction_context()
    key = ctx.get("season"), ctx.get("round")
    if not key[1] or (stage and key != stage):
        return await message.answer(
            tr("Этот этап недоступен. Откройте /predict.", "Round unavailable. Open /predict.")
        )
    if not await one(db.conn, "SELECT 1 FROM users WHERE id=? AND archived_at IS NULL", (uid,)):
        return
    if ctx["is_open"] and not (await service.get_prediction_profile(uid))["completed"]:
        await state.set_state(Dialog.name)
        await state.set_data({"stage": key})
        return await message.answer(
            tr(
                "Введите имя для таблицы прогнозов (2–40 символов).",
                "Enter a leaderboard name (2–40 characters).",
            )
        )
    draft = await bets.draft(db.conn, uid, key)
    saved = await service.get_user_prediction(uid, *key) or {}
    book = await bets.board(uid, ctx) or {"prices": {}, "participants": [], "saved": {}}
    now = datetime.now(UTC)
    cutoff = service.parse_utc(ctx.get("sprint_deadline_utc"))
    sprint = bool(ctx.get("has_sprint") and cutoff and now < cutoff)
    drivers = {p["code"]: p["name"] for p in await service.get_prediction_drivers(key[0])}
    picks = {k: saved.get(k) for k in FIELDS}
    if saved:
        picks["safety_car"] = bool(saved["safety_car"])
    if ctx["is_open"]:
        for k, v in draft.get("picks", {}).items():
            if k in book["saved"] or (k in service.SPRINT_FIELDS and not sprint):
                continue
            if (k == "safety_car" and isinstance(v, bool)) or (k != "safety_car" and v in drivers):
                picks[k] = v
    d = {
        "uid": uid,
        "ctx": ctx,
        "version": draft["version"],
        "event": ctx["event_name"],
        "book": book,
        "sprint": sprint,
        "drivers": drivers,
        "picks": picks,
        "bets": {},
        "titles": {},
        "answers": json.loads(saved.get("championship_json") or "null") or {},
    }
    if not ctx["is_open"]:
        return await message.answer(
            tr("Приём закрыт.", "Predictions closed.") + ("\n" + summary(d) if saved else ""), parse_mode=None
        )
    if not drivers:
        return await message.answer(tr("Состав пилотов недоступен.", "Driver list unavailable."))
    for k, v in draft.get("bets", {}).items():
        price = quote(d, k, v["choice"])
        if (
            k not in book["saved"]
            and price
            and (k == "contest" or (selected(d, k) == v["choice"] and price == v["odds"]))
        ):
            d["bets"][k] = {**v, "odds": price}
    if len(d["bets"]) < len(draft.get("bets", {})):
        await message.answer(
            tr(
                "Ставки с устаревшими коэффициентами сняты. Проверьте выбор.",
                "Bets with expired odds were removed. Review your picks.",
            )
        )
    titles = await get_championship_context(*key)
    for k in ("drivers", "constructors"):
        d["titles"][k] = [{a: c[a] for a in ("id", "name")} for c in titles.get(k, [])]
        answer = draft.get("championship", {}).get(k) or d["answers"].get(k) or {}
        match = next((c for c in d["titles"][k] if c["id"] == answer.get("id")), None)
        if match and type(answer.get("yes")) is bool:
            d["answers"][k] = {**match, "yes": answer["yes"]}
        else:
            d["answers"].pop(k, None)
    first = missing(d)
    await render(message, state, d, "pick" if first else "menu", first, edit=False)


@router.message(Command("predict", "predictions"))
async def command(message, state):
    await begin(message, state)


@router.callback_query(F.data.regexp(r"^predict:\d{4}:\d{1,3}$"))
async def start(callback, state):
    await safe_answer_callback(callback)
    if isinstance(callback.message, Message):
        await begin(callback.message, state, tuple(map(int, callback.data.split(":")[1:])))


@router.message(Dialog.name, F.text, ~F.text.startswith("/"))
async def name(message, state):
    uid = await get_or_create_user(message.chat.id)
    try:
        await service.save_prediction_profile(uid, message.text)
    except ValueError as exc:
        return await message.answer(bot_text(str(exc)))
    await begin(message, state, (await state.get_data())["stage"])


async def execute(message, state, d, action, *, edit=True):
    verb, *params = action
    ctx, uid = d["ctx"], d["uid"]
    key = ctx["season"], ctx["round"]
    if verb == "refresh":
        return await begin(message, state, key)
    if verb == "close":
        await state.clear()
        return await message.edit_text(
            tr("Черновик закрыт. Продолжить — /predict", "Draft closed. Resume with /predict")
        )
    if verb in ("pick", "menu", "review"):
        return await render(message, state, d, *action)
    if verb == "submit":
        current = await service.get_prediction_context()
        bets.check_context(current, *key)
        if missing(d) or uid != await get_or_create_user(message.chat.id):
            raise HTTPException(409)
        titles = await get_championship_context(*key)
        drivers = await service.get_prediction_drivers(key[0])
        await service.save_user_prediction(
            uid,
            *key,
            {
                **d["picks"],
                "championship": d["answers"],
                "draft_version": d["version"],
                "bet_version": d["book"].get("version"),
                "bets": d["bets"],
            },
            allowed_driver_codes={p["code"] for p in drivers},
            require_sprint=current["has_sprint"],
            deadline_utc=current["deadline_utc"],
            sprint_deadline_utc=current.get("sprint_deadline_utc"),
            betting_context=current,
            championship_context=titles if titles.get("status") == "ok" else None,
        )
        await state.clear()
        return await message.edit_text(
            tr("Прогноз сохранён", "Prediction saved") + "\n" + summary(d), parse_mode=None
        )
    if verb == "clear":
        d["bets"].clear()
    elif verb == "remove":
        d["bets"].pop(params[0], None)
    elif verb == "answer":
        kind, candidate, yes = params
        d["answers"][kind] = {**candidate, "yes": yes}
    else:
        field, value = params
        if verb == "choose":
            d["choice"] = value
            if quote(d, field, value):
                return await render(message, state, d, "amount", field)
            value = 0
        code = d["choice"]
        if value and not d["book"]["minimum"] <= value <= available(d, field):
            return await message.answer(tr("Проверьте сумму и лимит ставки.", "Check the amount and limit."))
        if field != "contest":
            d["picks"][field] = code == "1" if field == "safety_car" else code
        if value:
            d["bets"][field] = {"choice": code, "stake": value, "odds": quote(d, field, code)}
        else:
            d["bets"].pop(field, None)
    draft = bets.Draft(
        season=key[0],
        round=key[1],
        version=d["version"],
        picks=d["picks"],
        bets=d["bets"],
        championship={k: {"id": a["id"], "yes": a["yes"]} for k, a in d["answers"].items()},
    )
    d["version"] = await bets.save_draft(uid, ctx, draft)
    next_field = missing(d)
    await render(message, state, d, "pick" if next_field else "menu", next_field, edit=edit)


async def advance(message, state, d, action, edit=True):
    try:
        await execute(message, state, deepcopy(d), action, edit=edit)
    except (ValueError, HTTPException) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        if detail == "Insufficient balance":
            detail = "Недостаточно TT Coins"
        await message.answer(bot_text(str(detail)) + "\n/predict", parse_mode=None)


@router.callback_query(F.data.startswith("pick:"))
async def step(callback, state):
    d = await state.get_data()
    parts = callback.data.split(":")
    if (
        not isinstance(callback.message, Message)
        or len(parts) != 3
        or parts[1] != d.get("token")
        or not parts[2].isdecimal()
        or int(parts[2]) >= len(d.get("actions", []))
    ):
        return await safe_answer_callback(
            callback, tr("Кнопка устарела. Откройте /predict", "Expired. Open /predict")
        )
    await safe_answer_callback(callback)
    await advance(callback.message, state, d, d["actions"][int(parts[2])])


@router.message(Dialog.amount, F.text, ~F.text.startswith("/"))
async def custom(message, state):
    d = await state.get_data()
    raw = message.text.strip()
    if not raw.isdecimal() or len(raw) > 5 or not int(raw):
        return await message.answer(tr("Введите целое число больше нуля.", "Enter a positive integer."))
    await advance(message, state, d, ("stake", d["field"], int(raw)), edit=False)
