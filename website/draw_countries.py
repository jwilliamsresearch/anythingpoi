"""Draw docs/img/<country>.webp from a finished release: one dot for each of 10,000 places, coloured by group.

Only places inside the country are drawn. Outlines are from Natural Earth (public domain): download
ne_10m_admin_0_countries.geojson from https://github.com/nvkelso/natural-earth-vector and pass its path.

    uv run --with pillow --with shapely --with duckdb website/draw_countries.py ne_10m_admin_0_countries.geojson RELEASE_DIR
"""
import json
import math
import sys
from pathlib import Path

import duckdb
from PIL import Image, ImageColor, ImageDraw
from shapely.geometry import Point, shape
from shapely.prepared import prep

DOCS = Path(__file__).parent.parent / "docs"
COLOUR = {k: v["color"] for k, v in json.loads((DOCS / "taxonomy.json").read_text(encoding="utf-8"))["groups"].items()}
FILES = {"uk": "united-kingdom", "turkey": "turkiye"}
CODE = {"uk": "GBR", "germany": "DEU", "canada": "CAN", "turkey": "TUR", "netherlands": "NLD", "australia": "AUS"}
OUTLINE = {f["properties"]["ADM0_A3"]: shape(f["geometry"]) for f in json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["features"]}
SIZE, SCALE = 460, 3


def light(c):
    """Lift a colour so that it shows on a dark ground."""
    return tuple(round(v + (255 - v) * .42) for v in ImageColor.getrgb(c)) + (235,)



for path in map(Path, CODE):
    # Dots only: no names or other details reach the picture.
    rows = duckdb.sql(f"""SELECT lon, lat, "group" FROM '{sys.argv[2]}/{FILES.get(path.stem, path.stem)}-places.parquet'
        WHERE possible_repeat_of IS NULL ORDER BY md5(id || 'site') LIMIT 10000""").fetchall()
    inside = prep(OUTLINE[CODE[path.stem]].buffer(.02))
    rows = [r for r in rows if inside.contains(Point(r[0], r[1]))]
    # leave out the furthest half percent on each side, such as distant islands, so the country fills the frame
    cut = lambda v: (sorted(v)[len(v) // 200], sorted(v)[-len(v) // 200])
    (x0, x1), (y0, y1) = cut([r[0] for r in rows]), cut([r[1] for r in rows])
    merc = lambda y: math.log(math.tan(math.pi / 4 + math.radians(y) / 2))
    m0, m1 = merc(y0), merc(y1)
    w, h = math.radians(x1 - x0), m1 - m0
    k = (SIZE * SCALE * .9) / max(w, h)
    ox, oy = (SIZE * SCALE - w * k) / 2, (SIZE * SCALE - h * k) / 2
    im = Image.new("RGBA", (SIZE * SCALE,) * 2, (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for x, y, t in rows:
        px, py = ox + math.radians(x - x0) * k, SIZE * SCALE - oy - (merc(y) - m0) * k
        d.ellipse((px - 6, py - 6, px + 6, py + 6), fill=light(COLOUR.get(t, "#888888")))
    im.resize((SIZE, SIZE), Image.LANCZOS).save(DOCS / "img" / f"{path.stem}.webp", quality=88)
