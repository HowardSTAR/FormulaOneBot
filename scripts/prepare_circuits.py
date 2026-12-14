"""Convert reviewed f1-circuits GeoJSON into compact local flat centerlines."""

import hashlib
import json
import math
import sys
import unicodedata
from pathlib import Path

SHA256 = "71b8ca6b456994c34320f39c1f5682a09cab87f632e4eb3f5b318106ba609c63"


def prepare(source):
    if hashlib.sha256(source).hexdigest() != SHA256:
        raise ValueError("Review geometry and license before changing the pinned digest")
    output = {}
    for feature in json.loads(source)["features"]:
        line = feature["geometry"]
        props = feature["properties"]
        if line["type"] != "LineString":
            continue
        coords = line["coordinates"]
        lon, lat = coords[0]
        scale = math.cos(math.radians(lat))
        points = [[round((x - lon) * 111320 * scale), round((lat - y) * 111320)] for x, y in coords]
        key = "".join(
            c
            for c in unicodedata.normalize("NFD", props["Location"].lower())
            if c.isascii() and c.isalnum()
        )
        if key in output or len(points) < 10 or math.dist(points[-1], points[0]) > 150:
            raise ValueError(key)
        output[key] = {"name": props["Name"], "points": points}
    return output


if __name__ == "__main__":
    data = prepare(Path(sys.argv[1]).read_bytes())
    path = Path(__file__).resolve().parents[1] / "front/public/static/circuit/outlines.json"
    path.write_text(json.dumps(data, separators=(",", ":")) + "\n")
