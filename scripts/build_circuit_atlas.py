"""Bake reviewed lap markers onto licensed outlines. No network or runtime GIS dependency.

Distances are schematic ten-thousandths along each polyline. Turn numbers and activation
positions are reviewed inputs, never inferred from curvature. The two interior pit guides
are local coordinates in the rotated plane, for illustration only.
"""

import itertools
import json
import math
from bisect import bisect_right
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "front" / "public" / "static" / "circuit"
MARKERS = ROOT / "scripts" / "circuit_markers.json"
LAP = 10000


def bake(config, source):
    phi = math.radians(config["angle"])
    cos, sin = math.cos(phi), math.sin(phi)
    line = [(x * cos - y * sin, x * sin + y * cos) for x, y in source]
    if config["reverse"]:
        line.reverse()
    line[-1] = line[0]
    dist = [0.0]
    for a, b in itertools.pairwise(line):
        dist.append(dist[-1] + math.dist(a, b))
    lengths = [LAP * d / dist[-1] for d in dist]
    start = config["start"]

    def point(t):
        value = (t + start) % LAP
        j = bisect_right(lengths, value) - 1
        fraction = (value - lengths[j]) / (lengths[j + 1] - lengths[j])
        return tuple(v + (w - v) * fraction for v, w in zip(line[j], line[j + 1]))

    nodes = sorted(((l - start) % LAP, p) for l, p in zip(lengths, line))
    scale = 1550 / max(max(axis) - min(axis) for axis in zip(*line))

    def pos(p):
        return [round(a * scale) for a in p]

    def path(seq):
        return "M" + " ".join(f"{x},{y}" for x, y in map(pos, seq))

    def portion(a, b):
        if b < a:
            b += LAP
        inside = sorted(
            ((t - a) % LAP, p) for t, p in nodes if 0 < (t - a) % LAP < b - a
        )
        return path([point(a), *(p for _, p in inside), point(b)])

    s1, s2 = config["sectors"]
    turns = config["turns"]
    assert (
        0 < s1 < s2 < LAP
        and 0 < min(turns)
        and max(turns) < LAP
        and turns == sorted(set(turns))
    )
    assert all(0 < (b - a) % LAP < 3000 for a, b in config["zones"])
    assert all(0 < (b - a) % LAP < 2500 for a, b in config["timing"])
    first, *pit, last = config["pit"]
    assert first > 8000 and last < 3000
    bounds = [pos(p) for p in line + pit]
    x, y = zip(*bounds)
    margin = 130
    box = [
        min(x) - margin,
        min(y) - margin,
        max(x) - min(x) + 2 * margin,
        max(y) - min(y) + 2 * margin,
    ]
    corners = []
    samples = [pos(point(t)) for t in range(0, LAP, 18)]
    for n, t in enumerate(turns, 1):
        cx, cy = pos(point(t))
        x1, y1 = pos(point(t - 12))
        x2, y2 = pos(point(t + 12))
        angle = math.atan2(y2 - y1, x2 - x1)
        # Keep markers away from the road and resolve close pairs such as Baku T8–12.
        choices = []
        for r in [48, 70, 94, 117]:
            for delta in [90, -90, 60, -60, 120, -120, 30, -30, 150, -150, 0, 180]:
                a = angle + math.radians(delta)
                u, v = round(cx + r * math.cos(a)), round(cy + r * math.sin(a))
                if any(abs(u - x) < 62 and abs(v - y) < 54 for _, x, y in corners):
                    continue
                gap = min(math.dist((u, v), p) for p in samples)
                choices.append(
                    (min(50, gap) - r * 0.28 - abs(abs(delta) - 90) * 0.07, u, v)
                )
        _, u, v = max(choices)
        corners.append([n, u, v])
    finish = pos(point(0))

    def direction(t):
        a, b = point(t - 6), point(t + 6)
        return math.atan2(b[1] - a[1], b[0] - a[0])

    angle = direction(120)
    tip = point(120)

    def wing(delta):
        return [
            v - 30 / scale * w(angle + delta) for v, w in zip(tip, [math.cos, math.sin])
        ]

    timing = [[pos(point(a)), pos(point(b))] for a, b in config["timing"]]
    return {
        "zoneType": config["zoneType"],
        "name": config["name"],
        "season": config["season"],
        "source": config["source"],
        "viewBox": " ".join(map(str, box)),
        "sectors": [portion(0, s1), portion(s1, s2), portion(s2, LAP)],
        "corners": corners,
        "apex": [pos(point(t)) for t in turns],
        "pitLane": path([point(first), *pit, point(last)]),
        "zones": [portion(a, b) for a, b in config["zones"]],
        "timing": timing,
        "finish": finish,
        "finishAngle": round(math.degrees(direction(0)) + 90),
        "direction": path([wing(0.48), tip, wing(-0.48)]),
    }


def build():
    outlines = json.loads((ASSETS / "outlines.json").read_text())
    configs = json.loads(MARKERS.read_text())
    return {
        name: bake(cfg, outlines[cfg["location"]]["points"])
        for name, cfg in configs.items()
    }


if __name__ == "__main__":
    atlas = build()
    (ROOT / "front/src/assets/circuitAtlas.json").write_text(
        json.dumps(atlas, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
