"""Makes the pairs for a person to judge. usage: make.py OUT.json NAME:DIR:JOINED:REFUSED ...
Joined pairs are a plain random sample of each country's joins. Refused pairs are close together, in the same group, with
names partly alike. The page doesn't show which is which."""
import json, sys, duckdb
c = duckdb.connect(); pairs = []
for spec in sys.argv[2:]:
    name, d, n, m = spec.split(":")
    c.execute(f"CREATE OR REPLACE VIEW p AS SELECT * FROM '{d}/out/places.parquet'")
    c.execute(f"CREATE OR REPLACE VIEW j AS SELECT * FROM '{d}/out/joins.parquet'")
    c.execute(f"CREATE OR REPLACE VIEW v AS SELECT * FROM '{d}/overture.parquet'")
    ad = "concat_ws(', ', nullif(trim(concat_ws(' ', {0}.house_number, {0}.street)), ''), {0}.city)"
    va = "concat_ws(', ', v.addr_line, v.addr_city)"
    site = "regexp_extract(coalesce({}, ''), '^https?://(?:www[.])?([^/]+)', 1)"
    a = c.sql(f"""SELECT j.osm_id, j.overture_id, j.osm_name, j.overture_name, j.osm_kind, j.overture_kind, j.metres,
        CASE WHEN p.address_from='osm' THEN {ad.format('p')} ELSE '' END, {va},
        CASE WHEN p.website_from='osm' THEN {site.format('p.website')} ELSE '' END, {site.format('v.websites[1]')}, v.lat, v.lon, 1
        FROM j JOIN p USING (osm_id, overture_id) JOIN v ON v.id=j.overture_id ORDER BY md5(j.osm_id || 'judge1') LIMIT {n}""").fetchall()
    b = c.sql(f"""WITH o AS (SELECT *, floor(lat*1000) gy, floor(lon*1000) gx FROM p WHERE sources='osm'),
        u AS (SELECT p.*, floor(lat*1000)+dy gy, floor(lon*1000)+dx gx FROM p, (SELECT unnest([-1,0,1]) dx), (SELECT unnest([-1,0,1]) dy) WHERE sources='overture'),
        q AS (SELECT o.osm_id, u.overture_id, o.name a, u.name b, o.kind ka, u.kind kb,
          111200*sqrt(pow(o.lat-u.lat,2)+pow((o.lon-u.lon)*cos(radians(o.lat)),2)) m, {ad.format('o')} aa, {ad.format('u')} ab,
          {site.format('o.website')} wa, {site.format('u.website')} wb, u.lat, u.lon, 0 j,
          row_number() OVER (PARTITION BY o.osm_id ORDER BY jaro_winkler_similarity(lower(o.name), lower(u.name)) DESC) r
          FROM o JOIN u USING (gx, gy) WHERE o."group" = u."group" AND jaro_winkler_similarity(lower(o.name), lower(u.name)) BETWEEN 0.68 AND 1)
        SELECT * EXCLUDE (r) FROM q WHERE m <= 60 AND r = 1 ORDER BY md5(osm_id || 'judge1') LIMIT {m}""").fetchall()
    print(name, len(a), "joined,", len(b), "refused")
    pairs += [(name, *r) for r in a + b]
keys = "country osm_id overture_id a b kind_a kind_b metres addr_a addr_b site_a site_b lat lon joined".split()
pairs = [dict(zip(keys, r)) for r in pairs]
import hashlib
pairs.sort(key=lambda r: hashlib.md5((r["overture_id"] + "order").encode()).hexdigest())
json.dump(pairs, open(sys.argv[1], "w"), ensure_ascii=False)
