"""Stable names for constructors saved to favorites."""

RED_BULL_NAME = "Red Bull"
RED_BULL_ALIASES = (
    "Red Bull Racing",
    "Oracle Red Bull Racing",
    "Red Bull Racing Honda RBPT",
)
RED_BULL_KEYS = tuple(name.lower() for name in (RED_BULL_NAME, *RED_BULL_ALIASES, "red_bull"))


def favorite_team_name(name: str) -> str:
    return RED_BULL_NAME if name.strip(" ").lower() in RED_BULL_KEYS else name
