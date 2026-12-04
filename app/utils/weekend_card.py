"""Render the shareable weekend schedule with the site's circuit artwork."""
from collections import defaultdict
from datetime import datetime
from functools import lru_cache
from io import BytesIO
from math import hypot
from pathlib import Path
from xml.etree import ElementTree

from fontTools.pens.basePen import BasePen
from fontTools.svgLib.path import parse_path
from PIL import Image, ImageDraw, ImageFont

from app.utils.default import SESSION_NAME_RU

ROOT = Path(__file__).resolve().parents[2]
FONTS = ROOT / "app" / "assets" / "fonts"
DAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
ENGLISH_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class CircuitPen(BasePen):
    def __init__(self):
        super().__init__(None)
        self.paths = []

    def _moveTo(self, point):
        self.paths.append([point])

    def _lineTo(self, point):
        self.paths[-1].append(point)

    def _curveToOne(self, control1, control2, end):
        points = (self._getCurrentPoint(), control1, control2, end)
        for step in range(1, 9):
            t = step / 8
            weights = ((1-t)**3, 3*(1-t)**2*t, 3*(1-t)*t*t, t**3)
            self._lineTo(tuple(sum(point[axis] * weight for point, weight in zip(points, weights)) for axis in (0, 1)))

    def _closePath(self):
        self._lineTo(self.paths[-1][0])


@lru_cache(maxsize=64)
def circuit_outline(name):
    if not name or "/" in name or "\\" in name:
        return ()
    for source in ("public", "dist"):
        path = ROOT / "front" / source / "static" / "circuit" / f"{name}.svg"
        if not path.is_file():
            continue
        try:
            pen = CircuitPen()
            for element in ElementTree.parse(path).getroot().iter("{http://www.w3.org/2000/svg}path"):
                parse_path(element.attrib["d"], pen)
            # Same selection rule as the site's track map: keep the longest
            # route and omit secondary paths and decorative fragments.
            return max(pen.paths, key=lambda path: sum(hypot(b[0]-a[0], b[1]-a[1])
                       for a, b in zip(path, path[1:])), default=())
        except (OSError, ValueError, KeyError, ElementTree.ParseError):
            continue
    return ()


def draw_circuit(draw, points, box):
    if len(points) < 2:
        return
    left, top, right, bottom = box
    min_x, min_y = map(min, zip(*points))
    max_x, max_y = map(max, zip(*points))
    width, height = max(1, max_x - min_x), max(1, max_y - min_y)
    scale = min((right-left)/width, (bottom-top)/height)
    offset_x = (left+right-width*scale)/2
    offset_y = (top+bottom-height*scale)/2
    coords = [(offset_x+(x-min_x)*scale, offset_y+(y-min_y)*scale) for x, y in points]
    draw.line(coords, fill="#cad1db", width=7, joint="curve")


@lru_cache(maxsize=20)
def font(size, weight="Medium"):
    return ImageFont.truetype(str(FONTS / f"Jost-{weight}.ttf"), size)


def fit(draw, value, size, width, weight="Medium"):
    while size > 16 and draw.textlength(value, font(size, weight)) > width:
        size -= 1
    return font(size, weight)


def render_weekend_card(name, sessions, timezone, language, *, circuit=None, location=None, round_num=None, season=None):
    english = language == "en"
    groups = defaultdict(list)
    for session in sorted(sessions, key=lambda item: datetime.fromisoformat(item["utc_iso"])):
        start = datetime.fromisoformat(session["utc_iso"]).astimezone(timezone)
        label = session["name"] if english else SESSION_NAME_RU.get(session["name"], session["name"])
        groups[start.date()].append((label, start, session["name"] == "Race"))

    width, margin = 1080, 58
    height = 416 + 62 * len(groups) + 65 * len(sessions)
    card = Image.new("RGB", (width, height), "#101319")
    draw = ImageDraw.Draw(card)
    ink, muted, accent = "#fff7f2", "#bcc4d0", "#ff977f"
    right = width - margin

    draw.rounded_rectangle((32, 32, width-32, 325), radius=28, fill="#1c212a")
    draw_circuit(draw, circuit_outline(circuit or name), (650, 90, 985, 270))
    draw.text((margin, 54), "TurboTears", font=font(29, "Bold"), fill=accent)
    heading = "Weekend\nschedule" if english else "Расписание\nуик-энда"
    draw.multiline_text((margin, 99), heading, font=font(66, "Bold"), fill=ink, spacing=-13)
    draw.text((margin, 247), name, font=fit(draw, name, 36, 548, "Bold"), fill=ink)
    location_line = "  ·  ".join(filter(None, [
        (f"Round {round_num}" if english else f"Этап {round_num}") if round_num else "",
        location or "",
        str(season) if season else "",
    ]))
    if location_line:
        draw.text((margin, 291), location_line, font=fit(draw, location_line, 23, 548), fill=muted)

    y = 353
    for day, entries in groups.items():
        day_label = (ENGLISH_DAYS if english else DAYS)[day.weekday()]
        draw.line((margin, y, right, y), fill="#3a4350", width=2)
        draw.text((margin, y+12), f"{day:%d.%m}  /  {day_label}", font=font(27, "Bold"), fill=accent)
        y += 53
        for label, start, race in entries:
            if race:
                draw.rounded_rectangle((margin-14, y, right+14, y+56), 12, fill="#372522")
                draw.rounded_rectangle((margin-7, y+14, margin-3, y+42), 2, fill=accent)
            draw.text((margin+7, y+5), label, font=fit(draw, label, 33, 690, "Bold" if race else "Medium"), fill=ink)
            draw.text((right, y+1), start.strftime("%H:%M"), font=font(40, "Bold"),
                      fill=accent if race else ink, anchor="ra")
            y += 65
        y += 9

    offsets = {start.strftime("UTC%z") for entries in groups.values() for _, start, _ in entries}
    zones = " / ".join(f"{offset[:-2]}:{offset[-2:]}" for offset in sorted(offsets))
    footer = f"{str(timezone)}  ·  {zones}" if zones else str(timezone)
    draw.line((margin, height-58, right, height-58), fill="#3a4350", width=2)
    draw.text((margin, height-44), footer, font=fit(draw, footer, 23, right-margin), fill=muted)
    output = BytesIO()
    card.save(output, format="PNG")
    return output.getvalue()
