"""Puts the release together from six finished builds: data files, README, licences and checksums.

usage: make.py LICENCE_TEXTS_DIR OUT_DIR
Stops if a country hasn't passed every check, or if the README's column lists don't match the files.
"""
import hashlib, json, os, shutil, subprocess, sys
import duckdb

lic, out = sys.argv[1:3]
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COUNTRIES = [("Australia", "australia"), ("Canada", "canada"), ("Germany", "germany"), ("Netherlands", "in"), ("Türkiye", "turkiye"), ("United Kingdom", "uk")]
LICENCES = {  # from docs.overturemaps.org/attribution, read on 31 December 2026
    "meta": ("Meta", "CDLA Permissive 2.0"), "Microsoft": ("Microsoft", "CDLA Permissive 2.0"), "PinMeTo": ("PinMeTo", "CDLA Permissive 2.0"),
    "Krick": ("Krick", "CDLA Permissive 2.0"), "RenderSEO": ("RenderSEO", "CDLA Permissive 2.0"), "DAC": ("DAC", "CDLA Permissive 2.0"),
    "BrightQuery": ("BrightQuery", "CDLA Permissive 2.0"), "Birdeye": ("Birdeye", "CDLA Permissive 2.0"), "Uberall": ("Uberall", "CDLA Permissive 2.0"),
    "OpenTravel": ("OpenTravel Alliance", "CDLA Permissive 2.0"), "Foursquare": ("Foursquare", "Apache 2.0"), "AllThePlaces": ("AllThePlaces", "CC0 1.0")}
PLACES = """id|The place's id: `osm:` or `overture:`, then the id in that map
name|Name, from OpenStreetMap if it's there
group|One of 15 groups, such as `food_drink`, or `unsorted`
kind|One of the kinds in `categories.txt`, such as `bakery`
lon, lat|Position (WGS 84), from OpenStreetMap if it's there
sources|`osm`, `overture` or `both`
joined_by|The rule that joined the two records: `phone`, `website`, `address`, `same_name` or `similar_name`
possible_repeat_of|The id of another place here that this one may repeat. Leave out rows with a value to count each place once
phone, phone_from|A business phone number in international form, and the map it came from
website, website_from|Website, and the map it came from
street, house_number, postcode, city, address_from|Address, always whole from one map. Overture puts the house number in `street`
opening_hours, cuisine, wheelchair, operator|From OpenStreetMap
brand|Brand name
wikidata, wikidata_from|Wikidata id, and the map it came from
osm_id, osm_category|The OpenStreetMap record and its main tag
overture_id, overture_category|The Overture record (GERS id) and its category
overture_confidence, overture_status|Overture's own score, and whether it says the place is open
overture_datasets|Who supplied the Overture record
geometry|The position again, as a GeoParquet point"""
JOINS = """osm_id, overture_id|The two records
rule|The first rule that held
metres|Distance between them
names_alike, name_inside|How alike the names are, and how much of the shorter name is in the longer one, from 0 to 1
same_phone, same_website, same_address, same_kind|Whether each agrees. Empty if one of the maps doesn't say
osm_name, overture_name, osm_kind, overture_kind|Names and kinds in each map"""
c = duckdb.connect()
shutil.rmtree(out, ignore_errors=True); os.makedirs(out)
cols = lambda t: [x.strip() for l in t.split("\n") for x in l.split("|")[0].split(",")]
n = lambda x: f"{x:,}"
rows, acc, checks, files, total, both, used = [], [], {}, [], 0, 0, {}
for name, d in COUNTRIES:
    src = f"{root}/data/{d}"
    r = subprocess.run([sys.executable, f"{root}/scripts/check.py", src, f"{src}/out"], capture_output=True, text=True)
    if r.returncode or "all checks passed" not in r.stdout: sys.exit(f"{name} hasn't passed its checks:\n{r.stdout[-800:]}{r.stderr[-800:]}")
    rep, a = json.load(open(f"{src}/out/report.json")), json.load(open(f"{src}/out/accuracy.json"))
    slug = name.lower().replace("ü", "u").replace(" ", "-")
    for kind, table in (("places", PLACES), ("joins", JOINS)):
        f = f"{slug}-{kind}.parquet"; shutil.copyfile(f"{src}/out/{kind}.parquet", f"{out}/{f}")
        have = [x[0] for x in c.sql(f"DESCRIBE SELECT * FROM '{out}/{f}'").fetchall()]
        if sorted(have) != sorted(cols(table)): sys.exit(f"{f}: columns differ from the README: {set(have) ^ set(cols(table))}")
        assert hashlib.sha256(open(f"{out}/{f}", "rb").read()).hexdigest() == rep["outputs_sha256"][f"{kind}.parquet"], f
    s, h = rep["counts"]["places_by_source"], a["phones_hidden"]
    assert a["joins"]["total"] == s["both"] and sum(s.values()) == rep["places"]
    total += rep["places"]; both += s["both"]
    rows.append(f"| {name} | {n(rep['places'])} | {n(s['both'])} | {n(s['osm'])} | {n(s['overture'])} |")
    acc.append(f"| {name} | {n(a['moved_2km_all_of_these_are_mistakes']['total'])} | {n(s['both'])} | {100 * h['known_pairs_found'] / h['known_pairs_by_phone']:.0f}% of {n(h['known_pairs_by_phone'])} |")
    for ds, k in c.sql(f"SELECT d, count(*) FROM (SELECT unnest(string_split(overture_datasets, ',')) d FROM '{out}/{slug}-places.parquet') GROUP BY 1").fetchall():
        if ds != "Overture-signals": used[ds] = used.get(ds, 0) + k
    checks[name] = {"report": rep, "accuracy": a}
table = lambda t: "\n".join(f"| {', '.join(f'`{x.strip()}`' for x in l.split('|')[0].split(','))} | {l.split('|')[1]} |" for l in t.split("\n"))
missing = set(used) - set(LICENCES)
if missing: sys.exit(f"no licence recorded for {missing}")
sources = "\n".join(f"| {LICENCES[k][0]} | {LICENCES[k][1]} | {n(v)} |" for k, v in sorted(used.items(), key=lambda x: -x[1]))
readme = open(f"{root}/release/README.template.md").read()
for k, v in dict(TOTAL=n(total), BOTH=n(both), COUNTS="\n".join(rows), ACCURACY="\n".join(acc), PLACES=table(PLACES), JOINS=table(JOINS), SOURCES=sources).items():
    assert "{" + k + "}" in readme, k
    readme = readme.replace("{" + k + "}", v)
assert "{" not in readme
open(f"{out}/README.md", "w").write(readme)
json.dump(checks, open(f"{out}/checks.json", "w"), indent=1, ensure_ascii=False)
shutil.copyfile(f"{root}/categories.txt", f"{out}/categories.txt")
note = """AnythingPOI 1.0: sources and licences

The dataset as a whole is under the Open Database License 1.0 (ODbL). It was made by combining and changing:

- OpenStreetMap. Contains information from OpenStreetMap, (c) OpenStreetMap contributors, available under the ODbL 1.0.
  https://www.openstreetmap.org/copyright. Extracts from Geofabrik, 30 December 2026.
- Overture Maps Foundation, places and country borders, release 2026-12-16.0. https://overturemaps.org
""" + "\n".join(f"    Data from {a}. Available under {b}." for a, b in LICENCES.values()) + """
  Country borders come from Overture's divisions theme, which includes OpenStreetMap data.

The full texts of Foursquare's notice and the licences follow.
"""
note += f"\n\n{'=' * 30} Foursquare {'=' * 30}\n\n" + open(f"{lic}/foursquare-notice.txt").read() + """
Changes: Overture changed the data to its own form. AnythingPOI then changed it again: records were joined, cleaned and left
out.
"""
for f in ("ODbL-1.0", "CDLA-Permissive-2.0", "Apache-2.0", "CC0-1.0"): note += f"\n\n{'=' * 30} {f} {'=' * 30}\n\n" + open(f"{lic}/{f}.txt").read()
open(f"{out}/LICENCES.txt", "w").write(note)
names = sorted(os.listdir(out))
open(f"{out}/SHA256SUMS", "w").write("".join(f"{hashlib.sha256(open(f'{out}/{f}', 'rb').read()).hexdigest()}  {f}\n" for f in names))
json.dump({"total": total, "both": both}, open(f"{root}/data/release-totals.json", "w"))
print(n(total), "places,", n(both), "in both maps;", len(names) + 1, "files")
