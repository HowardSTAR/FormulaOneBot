"""Translate product copy using the language of the current Telegram update."""

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from pathlib import Path

from app.services.language import Language

BOT_LANGUAGE: ContextVar[Language] = ContextVar("bot_language", default="ru")
_PLACEHOLDER = re.compile(r"\{\{(\d+)\}\}")


@cache
def _english() -> dict[str, str]:
    path = Path(__file__).resolve().parents[1] / "locales" / "bot-en.json"
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def bot_locale(language: Language):
    token = BOT_LANGUAGE.set(language)
    try:
        yield
    finally:
        BOT_LANGUAGE.reset(token)


def bot_text(message: str, *values: str) -> str:
    template = _english().get(message, message) if BOT_LANGUAGE.get() == "en" else message
    if not values:
        return template
    return _PLACEHOLDER.sub(lambda match: values[int(match[1])], template)
