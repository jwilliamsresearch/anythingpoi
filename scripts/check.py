"""Checks a finished build against its inputs. Written separately from the Rust program, in SQL, so that a mistake in
one is unlikely to be repeated in the other.

usage: check.py IN_DIR OUT_DIR      exits with an error if anything fails
"""
import hashlib
import json
import sys

import duckdb
import shapely

src, out = sys.argv[1:3]
c = duckdb.connect()
c.execute("INSTALL spatial; LOAD spatial")
c.execute(f"CREATE VIEW p AS SELECT * FROM '{out}/places.parquet'")
c.execute(f"CREATE VIEW j AS SELECT * FROM '{out}/joins.parquet'")
c.execute(f"CREATE VIEW v AS SELECT * FROM '{src}/overture.parquet'")
report = json.load(open(f"{out}/report.json"))
bad = 0


def check(what, sql, want=0):
    global bad
    got = c.sql(sql).fetchall()[0][0]
    ok = got == want
    bad += not ok
    print(f"{'ok  ' if ok else 'FAIL'}  {what}" + ("" if ok else f": got {got}, expected {want}"))


check("the report's total is the number of places", "SELECT count(*) FROM p", report["places"])
check("no id is used twice", "SELECT count(*) - count(DISTINCT id) FROM p")
check("no OpenStreetMap record is used twice", "SELECT count(osm_id) - count(DISTINCT osm_id) FROM p")
check("no Overture record is used twice", "SELECT count(overture_id) - count(DISTINCT overture_id) FROM p")
check("every place has a name, a kind and a source",
      "SELECT count(*) FROM p WHERE name IS NULL OR trim(name) = '' OR kind IS NULL OR sources NOT IN ('osm','overture','both')")
check("sources match the ids", """SELECT count(*) FROM p WHERE sources <> CASE WHEN osm_id IS NULL THEN 'overture'
      WHEN overture_id IS NULL THEN 'osm' ELSE 'both' END""")
text = [r[0] for r in c.sql("DESCRIBE p").fetchall() if r[1] == "VARCHAR" and r[0] not in ("name",)]
check("no blank or 'nan' pretending to be a value",
      "SELECT count(*) FROM p WHERE " + " OR ".join(f"lower(trim(\"{t}\")) IN ('', 'nan', 'none', 'null')" for t in text))
check("every join is in both files, once", """SELECT count(*) FROM (SELECT osm_id, overture_id FROM p WHERE sources='both')
      FULL JOIN j USING (osm_id, overture_id) WHERE j.rule IS NULL OR osm_id IS NULL OR overture_id IS NULL""")
check("no join is over 150 m", "SELECT count(*) FROM j WHERE metres > 150")
check("same-name joins are within 100 m", "SELECT count(*) FROM j WHERE rule='same_name' AND metres > 100")
check("similar-name joins are within 50 m", "SELECT count(*) FROM j WHERE rule='similar_name' AND metres > 50")
check("join distances are right (recalculated from Overture's own file)", """SELECT count(*) FROM j
      JOIN p USING (osm_id, overture_id) JOIN v ON v.id = j.overture_id
      WHERE abs(j.metres - 2*6371008.8*asin(sqrt(pow(sin(radians(v.lat-p.lat)/2),2)
        + cos(radians(v.lat))*cos(radians(p.lat))*pow(sin(radians(v.lon-p.lon)/2),2)))) > 0.01""")
check("no closed place got in", "SELECT count(*) FROM p JOIN v ON v.id = p.overture_id WHERE v.operating_status='permanently_closed'")
mobile = r"^\+(316|447|491[567]|905|614)"
check("no mobile number is published", f"SELECT count(*) FROM p WHERE regexp_matches(phone, '{mobile}')")
check("every phone is in full international form", r"SELECT count(*) FROM p WHERE NOT regexp_matches(phone, '^\+[1-9]\d{6,14}$')")
check("no place comes only from the company register", """SELECT count(*) FROM p WHERE sources='overture'
      AND overture_datasets = 'BrightQuery'""")
social = "facebook|instagram|linkedin|twitter|tiktok|whatsapp|snapchat|pinterest|youtube"
check("no email address or social media page is published", f"""SELECT count(*) FROM p WHERE
      regexp_matches(lower(strip_accents(website)), '@|({social})[.]|(^|[/.])wa[.]me|//(www[.])?(fb[.]com|fb[.]me|t[.]me|x[.]com)') OR regexp_matches(operator, '@')""")
# People type their details into any field. Dates are taken out first, as 01.04.2025 - 31.10.2025 looks like a number.
gap = r"[ ().\-/\x{2013}\x{a0}]{0,3}"
details = "|".join([
    r"[[:alnum:]_.\-]@[[:alnum:]\-]{2,}[.][[:alpha:]]{2,}",                 # an email address
    rf"(\+|(^|[^0-9a-z])00)[1-9]({gap}[0-9]){{8,12}}([^0-9]|$)",                # +31 6 1234 5678
    rf"(^|[^0-9a-z.,]|[a-z]{{3}})0[1-9]({gap}[0-9]){{8,9}}([^0-9]|$)",                     # 06-12345678
    r"(^|[^0-9./\-])\(?[2-9][0-9]{2}[) .\-]{1,3}[2-9][0-9]{2}[ .\-]?[0-9]{4}([^0-9]|$)",   # 416 555 0123
    r"(^|[^[:alpha:]])(tel|telefon|telephone|phone|handy|gsm|fax)[.: ]{0,3}[0-9]([ /\-]?[0-9]){4}",
    r"(facebook|instagram|linkedin|twitter|tiktok|whatsapp)[.]com[^ ]*/",
    r"(^|[/ .])(wa[.]me|t[.]me|wa[.]link|wsend[.]co|iwtsp[.]com|wasap[.]my|m[.]me)/"])
dates = r"[0-9]{1,2}([./\-])[0-9]{1,2}[./\-]([0-9]{4}|[0-9]{2})|[0-9]{4}-[0-9]{2}-[0-9]{2}"


def no_details(table, columns):
    for t in columns:
        where = f"regexp_matches(regexp_replace(\"{t}\", '{dates}', 'x', 'g'), '{details}', 'i')"
        check(f"no phone number, email address or social media page in {table}.{t}", f"SELECT count(*) FROM {table} WHERE {where}")
        for r in c.sql(f"SELECT \"{t}\" FROM {table} WHERE {where} LIMIT 12").fetchall():
            print("       ", repr(r[0])[:160])


no_details("p", ["name", "street", "house_number", "postcode", "city", "opening_hours", "cuisine", "brand", "operator", "osm_category"])
no_details("j", ["osm_name", "overture_name"])
country = {"31": "6", "44": "7", "49": "1[567]", "90": "5", "61": "4"}
code = c.sql("SELECT phone[2:3] FROM p WHERE phone IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC LIMIT 1").fetchall()[0][0]
if code in country:  # a mobile number written out in a web address. Canada's can't be told from a page number.
    check("no mobile number in a website", f"""SELECT count(*) FROM p WHERE regexp_matches(website,
          '(^|[^0-9a-f])(0|{code}){country[code]}[0-9]{{{8 if code in ('31', '61') else 9}}}([^0-9a-f]|$)')""")
check("no WhatsApp link", "SELECT count(*) FROM p WHERE regexp_matches(website, '//(www[.])?(wa[.]link|walink[.]co|wsend[.]co|iwtsp[.]com|wasap[.]my|m[.]me)(/|$)')")
check("no ordinary North American number is published (they may be mobiles)",
      r"SELECT count(*) FROM p WHERE regexp_matches(phone, '^\+1') AND NOT regexp_matches(phone, '^\+1(8(00|33|44|55|66|77|88|99)|900|5)')")
home = "('trades','offices','personal_care','health','industry_farming')"
check("no Overture-only trade, practice or office without a business phone or website", f"""SELECT count(*) FROM p
      WHERE sources='overture' AND "group" IN {home} AND phone IS NULL AND website IS NULL""")
check("no operator's name for those kinds", f"SELECT count(*) FROM p WHERE \"group\" IN {home} AND operator IS NOT NULL")
check("joined places keep Overture's website when OpenStreetMap has none", f"""SELECT count(*) FROM p
      JOIN v ON v.id = p.overture_id WHERE p.website IS NULL AND len(v.websites) > 0
      AND regexp_matches(v.websites[1], '^https?://(www[.])?[a-z0-9-]+[.](nl|de|com|ca|uk|au|tr)/?$')
      AND NOT regexp_matches(v.websites[1], '({social})[.]|//(www[.])?(x|fb)[.]com|//www[.][a-z]+/?$|0[4-7][0-9]{{8,9}}')""")
check("a possible repeat points at a place that exists and isn't a repeat", """SELECT count(*) FROM p a
      LEFT JOIN p b ON a.possible_repeat_of = b.id
      WHERE a.possible_repeat_of IS NOT NULL AND (b.id IS NULL OR b.possible_repeat_of IS NOT NULL OR b.id = a.id)""")
check("the map point matches lon and lat", """SELECT count(*) FROM (SELECT lon, lat, ST_GeomFromWKB(geometry::WKB_BLOB) g FROM
      (SELECT lon, lat, ST_AsWKB(geometry) geometry FROM p)) WHERE ST_X(g) <> lon OR ST_Y(g) <> lat""")
# GEOS does the border tests. The program does its own, so the two are independent.
border = shapely.union_all(shapely.from_wkb([bytes(r[0]) for r in c.sql(f"SELECT wkb FROM '{src}/border.parquet'").fetchall()]))
shapely.prepare(border)


def inside(sql):
    d = c.sql(sql).fetchnumpy()
    return shapely.intersects_xy(border, d["lon"], d["lat"])


def expect_none(what, got):
    check(what, f"SELECT {int(got)}")


expect_none("a sample of 100,000 places is inside the border (checked with a different library)",
            (~inside("SELECT lon, lat FROM p USING SAMPLE reservoir(100000 ROWS) REPEATABLE (1)")).sum())
# Every record, not a sample. A website counts only if it has a real host and isn't a social media page.
own_site = f"""len(list_filter(websites, w -> regexp_matches(regexp_replace(trim(w), '^(https?://)?www[.]', '', 'i'), '^(https?://)?[^/?#\\s@]+[.][^/?#\\s@]+([/?#]|$)', 'i')
      AND NOT regexp_matches(lower(strip_accents(w)), '@|\\s|({social}|linktr)[.]|(^|//|[.])(wa[.]me|fb[.]com|fb[.]me|t[.]me|x[.]com|wa[.]link|walink[.]co|wsend[.]co|iwtsp[.]com|wasap[.]my|m[.]me)|//(www[.])?[^/]*(0[4-7]([-.]?[0-9]){{8,9}}|[2-9][0-9]{{2}}[-.][0-9]{{3}}[-.][0-9]{{4}})'))) > 0"""
expect_none("no open, named Overture place inside the border with its own website was lost", inside(f"""SELECT lon, lat FROM v
      WHERE coalesce(operating_status,'') <> 'permanently_closed' AND length(trim(name)) > 2
        AND (lower(trim(name)) NOT IN ('unknown', 'nan', 'none', 'null', 'n/a')
          OR regexp_matches(lower(websites[1]), '^(https?://)?(www[.])?' || lower(trim(name)) || '[.]'))
        AND NOT regexp_matches(trim(name), '^[^ ]+@[^ ]+$|^[^ ]*(://[^ ]*/|[.]com/)[^ ]+$|^(WhatsApp)?[^[:alpha:]]*[0-9][^[:alpha:]]*[0-9]{{2}}[^[:alpha:]]*$', 'i')
        AND len(list_filter(datasets, d -> d NOT IN ('Overture','BrightQuery'))) > 0 AND {own_site}
        AND NOT EXISTS (SELECT 1 FROM p WHERE p.overture_id = v.id)""").sum())
for name, want in report["outputs_sha256"].items():
    ok = hashlib.sha256(open(f"{out}/{name}", "rb").read()).hexdigest() == want
    bad += not ok
    print(f"{'ok  ' if ok else 'FAIL'}  {name} matches its checksum")
print("all checks passed" if not bad else f"{bad} checks failed")
sys.exit(bool(bad))
