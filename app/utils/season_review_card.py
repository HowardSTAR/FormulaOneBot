"""Season vote and game tables in the TurboTears results visual style."""
from io import BytesIO

from PIL import Image, ImageDraw

from app.utils.classification_card import BACKGROUND, MUTED, PANEL, RED, WHITE, _text


def render_season_review_card(season, title, subtitle, rows):
    count = len(rows)
    columns = 2 if count > 10 else 1
    rows_per_column = (count + columns - 1) // columns
    height = max(650, 306 + rows_per_column * 64)
    image = Image.new("RGB", (1080, height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.polygon([(770, 0), (1080, 0), (1080, 220), (690, 220)], fill="#260e13")
    draw.rectangle((48, 43, 92, 49), fill=RED)
    _text(draw, (109, 34), "TURBOTEARS  /  ИТОГИ СЕЗОНА", 24, 810, MUTED, True)
    _text(draw, (1032, 34), season, 24, 108, MUTED, True, "rt")
    _text(draw, (48, 88), title.upper(), 65, 984, WHITE, True)
    _text(draw, (48, 173), subtitle, 29, 984, MUTED)
    draw.line((48, 231, 1032, 231), fill="#34343d", width=2)

    if not rows:
        _text(draw, (48, 282), "Нет результатов за сезон", 42, 984, WHITE, True)
    for index, row in enumerate(rows):
        column, line = divmod(index, rows_per_column)
        width = 480 if columns == 2 else 984
        x, y = 48 + column * 504, 252 + line * 64
        highlighted = row["place"] == 1
        fill, accent = ("#33191e", "#ff6963") if highlighted else (PANEL, MUTED)
        draw.rounded_rectangle((x, y, x + width, y + 56), radius=8, fill=fill)
        if highlighted:
            draw.rounded_rectangle((x, y + 5, x + 5, y + 51), radius=2, fill=RED)
        _text(draw, (x + 14, y + 11), row["place"], 30, 48, accent, True)
        name_top = y + (5 if row["detail"] else 13)
        _text(draw, (x + 70, name_top), row["name"], 30 if columns == 2 else 37, width - 200, WHITE, True)
        if row["detail"]:
            _text(draw, (x + 70, y + 32), row["detail"], 17, width - 200, MUTED)
        _text(draw, (x + width - 14, y + 13), row["value"], 30, 108, accent, True, "rt")

    draw.line((48, height - 49, 1032, height - 49), fill="#34343d", width=1)
    _text(draw, (48, height - 34), "F1HUB.RU", 18, 310, "#ff6963", True)
    stream = BytesIO()
    image.save(stream, format="PNG", optimize=True)
    return stream.getvalue()
