#!/usr/bin/env bash
# Downloads one country's inputs and checks them.   usage: fetch.sh NAME CODE GEOFABRIK_PATH OSM_DATE OVERTURE_RELEASE
set -euo pipefail
name=$1 code=$2 path=$3 date=$4 release=$5
cd "$(dirname "$0")/.."; d=data/$name; mkdir -p "$d"
f=$(basename "$path")-$date.osm.pbf
if [ ! -f "$d/$f" ]; then
  curl -fsSL --retry 5 -C - -o "$d/part" "https://download.geofabrik.de/$path-$date.osm.pbf"
  sum=$(curl -fsSL --retry 5 "https://download.geofabrik.de/$path-$date.osm.pbf.md5" | cut -d' ' -f1)
  [ "$(md5sum "$d/part" | cut -d' ' -f1)" = "$sum" ] || { echo "$name: the download doesn't match its checksum"; exit 1; }
  mv "$d/part" "$d/$f"
fi
ln -sf "$f" "$d/osm.pbf"
[ -f "$d/overture.parquet" ] || uv run -q --with duckdb==1.5.4 python scripts/fetch_overture.py "$release" "$code" "$d" > "$d/overture.log"
echo "$name ready"
