"""An outside check: is every official Dutch primary school in the data, once?

The list is the Dutch government's own (DUO, "vestigingenbo.csv", CC BY). AnythingPOI doesn't use it.
usage: schools.py SCHOOLS.csv OUT_DIR
"""
import json
import sys
import duckdb

c = duckdb.connect()
c.execute("CREATE MACRO pc(s) AS upper(regexp_replace(s, '[^A-Za-z0-9]', '', 'g'))")
c.execute("CREATE MACRO num(s) AS nullif(regexp_extract(s, '(\\d+)', 1), '')")
c.execute("CREATE MACRO host(s) AS regexp_extract(lower(s), '^(?:https?://)?(?:www\\.)?([^/?#]+)', 1)")
c.execute(f"""CREATE TABLE s AS SELECT "VESTIGINGSCODE" AS code, "VESTIGINGSNAAM" AS name, pc("POSTCODE") AS pc,
  num("HUISNUMMER-TOEVOEGING") AS house, right(regexp_replace(coalesce("TELEFOONNUMMER",''),'\\D','','g'),9) AS phone
  FROM read_csv('{sys.argv[1]}', all_varchar=true)""")
c.execute(f"""CREATE TABLE p AS SELECT id, name, kind, sources, possible_repeat_of AS rep, pc(postcode) AS pc,
  coalesce(num(house_number), num(regexp_extract(street, '\\s(\\d+\\s?[A-Za-z]?)$', 1))) AS house,
  right(regexp_replace(coalesce(phone,''),'\\D','','g'),9) AS phone
  FROM '{sys.argv[2]}/places.parquet' WHERE "group" = 'education'""")
c.execute("""CREATE TABLE m AS SELECT DISTINCT s.code, p.id, p.sources, p.rep, p.name, p.kind, s.name AS official,
    jaro_winkler_similarity(lower(s.name), lower(p.name)) AS alike
  FROM s JOIN p ON (s.pc = p.pc AND s.house = p.house) OR (length(s.phone) = 9 AND s.phone = p.phone)""")
one = lambda q: c.sql(q).fetchall()[0][0]
n = one("SELECT count(*) FROM s")
found = one("SELECT count(DISTINCT code) FROM m")
r = {
    "official_schools": n, "found": found, "found_percent": round(100 * found / n, 1),
    "found_in_both_maps": one("SELECT count(DISTINCT code) FROM m WHERE sources = 'both'"),
    "schools_listed_more_than_once_under_nearly_the_same_name": one("""SELECT count(*) FROM (SELECT code FROM m
        WHERE rep IS NULL AND kind = 'school' AND alike > 0.9 GROUP BY code HAVING count(*) > 1)"""),
}
print(json.dumps(r, indent=2))
json.dump(r, open(f"{sys.argv[2]}/schools.json", "w"), indent=2)
