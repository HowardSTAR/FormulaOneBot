"""English presentation of verified race highlights stored by the chronicle."""
import re

from app.utils.localized_text import BOT_LANGUAGE


_PENALTY_REASONS = {
    "за провоцирование столкновения": "for causing a collision",
    "за превышение скорости на пит-лейне": "for speeding in the pit lane",
    "за нарушение пределов трассы": "for exceeding track limits",
    "за выезд за пределы трассы с получением преимущества": "for leaving the track and gaining an advantage",
    "за нарушение режима жёлтых флагов": "for a yellow flag infringement",
    "за небезопасный выпуск из боксов": "for an unsafe release",
    "за фальстарт": "for a false start",
    "за вытеснение другого пилота за пределы трассы": "for forcing another driver off track",
    "за невыполнение указаний дирекции гонки": "for failing to follow the race director’s instructions",
    "за обгон в режиме машины безопасности": "for overtaking under the Safety Car",
    "за игнорирование синих флагов": "for ignoring blue flags",
}

_FLAG_HEADLINES = {
    "Гонку остановили красным флагом.": "The race was stopped under a red flag.",
    "красный флаг.": "Red flag.",
    "На трассу выпустили машину безопасности — гонка продолжилась за ней.":
        "The Safety Car was deployed and the race continued behind it.",
    "Включили VSC — пилотов обязали соблюдать заданный темп.":
        "The Virtual Safety Car was deployed and drivers had to maintain the prescribed pace.",
}


def _car_names(text: str) -> str:
    return re.sub(r"машин[аой]+ №(\d+)", r"car #\1", text, flags=re.IGNORECASE)


def telegram_highlight_title(item: dict) -> str:
    title = item["title"]
    if BOT_LANGUAGE.get() != "en":
        return title

    # PostgreSQL holds already verified Russian headlines, including finalized
    # snapshots. Translate their stable formats without rerunning the parser.
    prefix = ""
    lap = re.match(r"Круг (\d+): ", title)
    if lap:
        prefix, title = f"Lap {lap[1]}: ", title[lap.end():]
    elif title.startswith("После финиша: "):
        prefix, title = "After the finish: ", title.removeprefix("После финиша: ")

    if title in _FLAG_HEADLINES:
        return prefix + _FLAG_HEADLINES[title]
    if match := re.fullmatch(r"(.+) получил (\d+)-секундный штраф(?: (.+))?\.", title):
        reason = _PENALTY_REASONS.get(match[3], "")
        text = f"{_car_names(match[1])} received a {match[2]}-second penalty"
        return prefix + text + (f" {reason}." if reason else ".")
    if match := re.fullmatch(r"(.+) получил (штраф проездом через пит-лейн|дисквалификацию|штраф stop-and-go)(?: на (\d+) с)?\.", title):
        sanction = {
            "штраф проездом через пит-лейн": "a drive-through penalty",
            "дисквалификацию": "a disqualification",
            "штраф stop-and-go": f"a {match[3] + '-second ' if match[3] else ''}stop-and-go penalty",
        }[match[2]]
        return f"{prefix}{_car_names(match[1])} received {sanction}."
    if match := re.fullmatch(r"Дирекция сообщила о столкновении: (.+)\.", title):
        return f"{prefix}Race control reported a collision involving {_car_names(match[1])}."
    if match := re.fullmatch(r"(.+) (попал в аварию|столкнулся с (.+?))(?: в повороте (\d+))?\.", title):
        detail = f"collided with {_car_names(match[3])}" if match[3] else "crashed"
        turn = f" at Turn {match[4]}" if match[4] else ""
        return f"{prefix}{_car_names(match[1])} {detail}{turn}."
    if match := re.fullmatch(r"(.+) обогнал (.+), вышел на P(\d+) и сохранил эту позицию до финиша\.", title):
        return f"{prefix}{match[1]} passed {match[2]} for P{match[3]} and held the position to the finish."
    if not re.search(r"[А-Яа-яЁё]", title):
        return prefix + title
    return prefix + {
        "incident": "Race control reported an incident.",
        "penalty": "The stewards issued a penalty.",
        "retained_overtake": "A driver gained a position on track and held it to the finish.",
    }.get(item.get("category"), "See the race report for this highlight.")
