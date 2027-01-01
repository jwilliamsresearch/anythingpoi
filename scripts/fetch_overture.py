"""Save Overture's places and border for one country, unchanged, as local files.

usage: fetch_overture.py RELEASE COUNTRY_CODE OUT_DIR
Places are taken from the rectangle around the country. The Rust program cuts them to the border.
"""
import sys
import duckdb

release, country, out = sys.argv[1:4]
base = f"s3://overturemaps-us-west-2/release/{release}"
con = duckdb.connect()
con.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial; SET s3_region='us-west-2'")
con.execute(f"""
  CREATE TABLE border AS
  SELECT id, class, is_land, is_territorial, geometry, bbox
  FROM read_parquet('{base}/theme=divisions/type=division_area/*', hive_partitioning=1)
  WHERE country = '{country}' AND subtype = 'country'""")
print(con.sql("SELECT id, class, is_land, is_territorial, bbox FROM border").fetchall())
con.execute(f"""COPY (SELECT id, class, is_land, is_territorial, ST_AsWKB(geometry)::BLOB AS wkb FROM border ORDER BY id)
  TO '{out}/border.parquet' (FORMAT parquet)""")
x0, y0, x1, y1 = con.sql(
    "SELECT min(bbox.xmin), min(bbox.ymin), max(bbox.xmax), max(bbox.ymax) FROM border").fetchall()[0]
con.execute(f"""
  COPY (
    SELECT id, version, ST_X(geometry) AS lon, ST_Y(geometry) AS lat, confidence, operating_status,
      names."primary" AS name, map_values(names.common) AS names_common,
      basic_category, taxonomy."primary" AS category, taxonomy.hierarchy AS category_path,
      websites, phones, emails, socials, brand.wikidata AS brand_wikidata, brand."names"."primary" AS brand_name,
      addresses[1].freeform AS addr_line, addresses[1].locality AS addr_city,
      addresses[1].postcode AS addr_postcode, addresses[1].country AS addr_country,
      list_sort(list_distinct(list_transform(sources, s -> s.dataset))) AS datasets
    FROM read_parquet('{base}/theme=places/type=place/*', hive_partitioning=1)
    WHERE bbox.xmin BETWEEN {x0} AND {x1} AND bbox.ymin BETWEEN {y0} AND {y1}
    ORDER BY id
  ) TO '{out}/overture.parquet' (FORMAT parquet, COMPRESSION zstd)""")
print(con.sql(f"SELECT count(*), count(DISTINCT id) FROM '{out}/overture.parquet'").fetchall())
print(con.sql(f"SELECT operating_status, count(*) FROM '{out}/overture.parquet' GROUP BY 1").fetchall())
print(con.sql(f"SELECT category_path[1], count(*) FROM '{out}/overture.parquet' GROUP BY 1 ORDER BY 2 DESC").fetchall())
