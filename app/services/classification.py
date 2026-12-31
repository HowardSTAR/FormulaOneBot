"""Shared rules for the race, sprint, comparison and prediction endpoints."""
import math
from collections import Counter

import pandas as pd


def finite_number(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def points_confirmed(frame) -> bool:
    """An incomplete live classification or missing score must not become a zero."""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return False
    if "DataComplete" in frame and not frame["DataComplete"].eq(True).fillna(False).all():
        return False
    if "Abbreviation" in frame:
        codes = [str(code).strip().upper() if pd.notna(code) else "" for code in frame["Abbreviation"]]
        if len(set(codes)) != len(codes) or any(not code or "?" in code for code in codes):
            return False
    if any("?" in str(value) for field in ("FirstName", "LastName") if field in frame for value in frame[field]):
        return False
    field = "Points" if "Points" in frame else "points"
    if field not in frame or any(finite_number(value) is None for value in frame[field]):
        return False
    if len(frame) >= 10 and "Position" in frame:
        top = pd.to_numeric(frame["Position"], errors="coerce").between(1, 10)
        if not any(float(value) != 0 for value in frame.loc[top, field]):
            return False
    return True


def confirmed_positions(pairs) -> dict[int, str]:
    """Retain explicit, unambiguous place/code pairs without closing gaps."""
    rows = []
    for raw_position, raw_code in pairs:
        number = finite_number(raw_position)
        position = int(number) if number and number > 0 and number.is_integer() else None
        code = str(raw_code).strip().upper() if pd.notna(raw_code) else ""
        rows.append((position, code))
    places = Counter(place for place, _ in rows)
    drivers = Counter(code for _, code in rows)
    return {
        place: code for place, code in rows
        if place and places[place] == 1 and drivers[code] == 1
        and code not in {"NAN", "NONE", "NULL"} and 2 <= len(code) <= 4
        and code.isascii() and code.isalnum() and not code.isdigit()
    }


def complete_order(pairs) -> bool:
    """Every row must correspond to exactly one driver and one consecutive place."""
    pairs = list(pairs)
    return bool(pairs) and set(confirmed_positions(pairs)) == set(range(1, len(pairs) + 1))


def qualifying_order_confirmed(rows) -> bool:
    """A valid P1 cannot make an incomplete or ambiguous classification final."""
    return (
        isinstance(rows, (list, tuple))
        and all(isinstance(row, dict) and row.get("DataComplete", True) is True for row in rows)
        and complete_order((row.get("position"), row.get("driver")) for row in rows)
    )


def publishable_results(frame, *, minimum=10) -> bool:
    """Reject partial race/sprint feeds before automated posts or settlement."""
    return (
        isinstance(frame, pd.DataFrame)
        and len(frame) >= minimum
        and {"Position", "Abbreviation", "Points"}.issubset(frame)
        and points_confirmed(frame)
        and complete_order(zip(frame["Position"], frame["Abbreviation"]))
        and all(float(value) >= 0 for value in frame["Points"])
        and all(float(points) > 0 for place, points in zip(frame["Position"], frame["Points"]) if float(place) == 1)
    )
