"""Prints a fixed random sample of joins from each rule, to read by eye. usage: sample.py OUT_DIR PER_RULE SEED"""
import sys
import duckdb
out, n, seed = sys.argv[1], int(sys.argv[2]), sys.argv[3]
for rule in ("phone", "website", "address", "same_name", "similar_name"):
    print(f"\n{rule}")
    for r in duckdb.sql(f"""SELECT osm_name, overture_name, osm_kind, overture_kind, round(metres)::INT, same_phone, same_website, same_address
        FROM '{out}/joins.parquet' WHERE rule='{rule}' ORDER BY md5(osm_id || '{seed}') LIMIT {n}""").fetchall():
        flags = "".join(k if v else k.lower() if v is False else "." for k, v in zip("PWA", r[5:]))
        print(f"  {r[0]}  =  {r[1]}   [{r[2]} / {r[3]}] {r[4]}m {flags}")
