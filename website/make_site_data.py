"""Makes the website's map data and its list of categories from a finished release. Needs duckdb.

usage: python website/make_site_data.py RELEASE_DIR
Then run draw_countries.py for the pictures.
"""
import json
import re
import sys
from pathlib import Path

import duckdb

release, DOCS = Path(sys.argv[1]), Path(__file__).parent.parent / "docs"
FILES = {"uk": "united-kingdom", "germany": "germany", "canada": "canada", "turkey": "turkiye", "netherlands": "netherlands", "australia": "australia"}
GROUPS = {  # name and colour for each group
    "food_drink": ("Food and drink", "#cc2200"), "shops": ("Shops", "#0055aa"), "personal_care": ("Personal care", "#aa2266"),
    "health": ("Health", "#cc7700"), "education": ("Education", "#007777"), "culture_fun": ("Culture and fun", "#cc1133"),
    "sport_outdoors": ("Sport and outdoors", "#228833"), "stays": ("Places to stay", "#cc5500"), "transport": ("Transport", "#445566"),
    "money": ("Money", "#007744"), "public_services": ("Public services", "#4444bb"), "community": ("Community", "#6633aa"),
    "offices": ("Offices", "#113388"), "trades": ("Trades", "#009955"), "industry_farming": ("Industry and farming", "#885500"),
    "unsorted": ("Unsorted", "#888888")}

kinds, group = {}, None  # [skip] lists what is left out
for line in (release / "categories.txt").read_text(encoding="utf-8").splitlines():
    if m := re.match(r"\[(\w+)\] (.+)", line):
        group = m[1]
        if group == "skip":
            break
        kinds[group] = {"name": GROUPS[group][0], "color": GROUPS[group][1], "about": m[2], "kinds": []}
    elif line.strip() and not line.startswith("#"):
        kinds[group]["kinds"].append(line.split("|")[0].strip())
kinds.setdefault("unsorted", {"name": "Unsorted", "color": "#888888", "about": "No group fits, and it is never guessed", "kinds": ["unsorted"]})
assert set(kinds) == set(GROUPS), set(kinds) ^ set(GROUPS)
(DOCS / "taxonomy.json").write_text(json.dumps({"groups": kinds}, indent=1), encoding="utf-8")
print(len(kinds) - 1, "groups,", sum(len(v["kinds"]) for k, v in kinds.items() if k != "unsorted"), "kinds")

# The map shows selected POIs.
LEFT_OUT = ("education", "offices", "trades", "health", "personal_care", "industry_farming", "community", "unsorted")
same = lambda c: f"regexp_replace(lower(strip_accents({c})), '[^[:alnum:]]', '', 'g')"
duckdb.sql(f"""CREATE TABLE chains AS SELECT *, {same('brand')} AS b FROM (SELECT lon, lat, id, brand, "group", kind, sources,
    parse_filename(filename) AS file, name FROM read_parquet('{release}/*-places.parquet', filename = true)
    WHERE brand IS NOT NULL AND possible_repeat_of IS NULL AND "group" NOT IN {LEFT_OUT}
      AND ("group" <> 'money' OR kind IN ('bank', 'cash_machine', 'currency_exchange')) AND NOT regexp_matches(name, 'librar', 'i')) WHERE {same('name')} = {same('brand')}""")
duckdb.sql("DELETE FROM chains WHERE b = '' OR b IN (SELECT b FROM chains GROUP BY b HAVING count(*) < 100)")
print(duckdb.sql("SELECT count(DISTINCT b) FROM chains").fetchone()[0], "chains,", duckdb.sql("SELECT count(*) FROM chains").fetchone()[0], "places")
for short, name in FILES.items():
    rows = duckdb.sql(f"""SELECT lon, lat, brand, "group", kind, sources FROM chains WHERE file = '{name}-places.parquet'
        ORDER BY md5(id || 'site') LIMIT 10000""").fetchall()  # the same places every time
    places = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(r[0], 5), round(r[1], 5)]},
               "properties": dict(zip(("name", "group", "kind", "sources"), r[2:]))} for r in rows]
    (DOCS / "sample" / f"{short}.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": places}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(name, len(places))
