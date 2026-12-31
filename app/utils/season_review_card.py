"""Variable-length season standings for Telegram, with a procedural finish flag."""
from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw

from app.utils.classification_card import _font, _text
from app.utils.localized_text import bot_text

INK = "#101521"
PAPER = "#f4f6fb"
SLATE = "#4e596e"
ACCENTS = {
    "predictions": "#ffcc66", "reaction": "#ff826d", "reflex": "#bcaaff",
    "emerald": "#64e4bd", "stages": "#88c9ff", "drivers": "#ffa480",
}


def _flag(accent):
    # Map a checkerboard onto a tapering ribbon. The same wave sets the
    # displacement and highlights, so that each fold follows the fabric.
    y, x = np.mgrid[0:600, 0:1160].astype(np.float32) / 2
    t = x / 580
    phase = x / 57 + y / 137
    v = (y - 301 + .51*x + (15 + 41*t)*np.sin(phase)) / (12 + 61*t)
    u = (x + .29*y) / 64 + .43*np.sin(phase) - .16*v
    light = .73 + .24*np.cos(phase) + .09*np.sin(2*phase)
    check = ((np.floor(u) + np.floor(v)) % 2).astype(bool)
    shade = np.where(check, light, .055 + .12*light**3)
    color = np.array(list(bytes.fromhex(accent[1:])), dtype=np.float32)
    rgb = shade[..., None] * color + (np.maximum(light - .85, 0) * 295)[..., None]
    opacity = np.clip((t - .16) * 2.12, 0, 1) * (np.abs(v) < 3)
    rgba = np.dstack((rgb, opacity * 255)).clip(0, 255).astype(np.uint8)
    return Image.fromarray(rgba).resize((580, 300), Image.Resampling.LANCZOS)


def _line(draw, x, y, value, size, width, color=INK, bold=True, right=False):
    text = " ".join(str(value).split())
    while size > 28 and draw.textlength(text, font=_font(size, bold)) > width:
        size -= 2
    font = _font(size, bold)
    if draw.textlength(text, font=font) > width:
        while text and draw.textlength(text + "…", font=font) > width:
            text = text[:-1]
        text += "…"
    draw.text((x, y), text, fill=color, font=font, anchor="rm" if right else "lm")


def render_season_review_card(season, title, subtitle, rows, *, slug="", stamp="", demo=False):
    kind = slug.split("-")[0]
    accent = ACCENTS.get(kind, "#ffcc66")
    forecast = kind == "predictions"
    grid = kind == "reflex"
    votes = kind in {"stages", "drivers"}
    spacing = 105 if forecast else 80 if len(rows) > 10 else 96
    top = 342
    height = top + max(len(rows), 1) * spacing + 98
    image = Image.new("RGB", (1080, height), PAPER)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1080, 275), fill=INK)
    flag = _flag(accent)
    image.paste(flag, (500, -24), flag)
    _text(draw, (46, 34), bot_text("Итоги сезона {{0}}", str(season)), 37, 490, accent, True)
    _text(draw, (42, 99), title, 90, 638, PAPER, True)
    _text(draw, (46, 208), subtitle, 34, 716, PAPER)
    metric = {"predictions": "Очки", "drivers": "Голоса", "stages": "Оценка",
              "reflex-timed": "Очки"}.get(slug, "Время")
    subject = {"drivers": "Пилот", "stages": "Гран-при"}.get(slug, "Участник")
    _line(draw, 24, 306, bot_text("Место"), 28, 110, SLATE)
    _line(draw, 150, 306, bot_text(subject), 30, 410, SLATE)
    _line(draw, 1034, 306, bot_text(metric), 30, 215, SLATE, right=True)
    column = "Этапов" if forecast else "Поле" if grid else "Оценок" if kind == "stages" else ""
    if column:
        _line(draw, 768, 306, bot_text(column), 30, 145, SLATE, right=True)

    for index, row in enumerate(rows):
        y = top + index * spacing
        mid = y + spacing // 2 - 3
        winner = row["place"] == 1
        color = PAPER if winner else INK
        secondary = accent if winner else SLATE
        if winner:
            draw.rectangle((0, y, 1080, y + spacing - 1), fill=INK)
            draw.polygon([(0, y), (140, y), (109, y + spacing), (0, y + spacing)], fill=accent)
        elif index:
            draw.line((44, y, 1034, y), "#cfd5df", width=2)
        _line(draw, 44, mid, row["place"], 46, 68, INK if winner else SLATE)
        name_width = 480 if column else 625
        name_y = mid - 18 if forecast else mid
        _line(draw, 150, name_y, row["name"], 44, name_width, color)
        if forecast:
            label = "Этап " if row["count"] == 1 else "Этапы "
            _line(draw, 150, mid + 24, bot_text(label) + row["detail"], 30, 630, secondary, False)
            _line(draw, 768, name_y, row["count"], 41, 118, color, right=True)
        elif column:
            _line(draw, 768, mid, row["detail"], 37, 136, secondary, right=True)
        _line(draw, 1034, mid, row["value"], 50, 242 if not column else 220,
              accent if winner else INK, right=True)

    if not rows:
        _line(draw, 44, top + 44, bot_text("Нет результатов за сезон"), 36, 950)
    draw.rectangle((0, height - 98, 1080, height), fill=INK)
    _line(draw, 44, height - 52, "TurboTears", 39, 215, accent)
    footer = stamp or bot_text("Выбор сообщества" if votes else "Зачёт прогнозов")
    if demo:
        footer = bot_text("Демо   /   ") + footer
    _line(draw, 1034, height - 50, footer, 30, 748, PAPER, False, right=True)
    stream = BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()
