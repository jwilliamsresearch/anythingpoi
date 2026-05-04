"""Extract POIs from an OSM PBF file using PyOsmium.

Extraction philosophy (per spec):
  1. Accept any feature with a 'name' or 'brand' tag.
  2. Reject if its primary tag falls on the non-POI blocklist.
  3. Compute centroid for way/area geometries via WKBFactory + Shapely.
  4. Classify via taxonomy crosswalk; uncategorised → Other / Uncategorised.

An optional bbox=(min_lon, min_lat, max_lon, max_lat) clips features spatially,
so a large province/country PBF can be used for a city-level test run.
"""

import logging

import osmium
import osmium.geom
from shapely.wkb import loads as wkb_loads
import pandas as pd

from pipeline.taxonomy.crosswalk import classify_osm, _KEY_PRIORITY

BboxTuple = tuple[float, float, float, float] | None

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Non-POI blocklist
# ---------------------------------------------------------------------------
# Maps tag key → set of blocked values, or "ALL" meaning block everything.
_BLOCKLIST: dict[str, set | str] = {
    "highway":   "ALL_EXCEPT",  # handled specially — allow bus_stop/rest_area/services
    "boundary":  "ALL",
    "route":     "ALL",
    "waterway":  {"river", "stream", "canal", "drain", "ditch"},
    "railway":   {"rail", "tram", "subway", "light_rail", "monorail"},
    "power":     {"line", "minor_line", "cable"},
    "natural":   {"coastline", "wood", "water", "scrub", "grassland",
                  "heath", "wetland", "bare_rock", "sand", "beach"},
    "landuse":   {"residential", "farmland", "forest", "meadow", "grass",
                  "orchard", "vineyard", "cemetery"},
    "place":     {"continent", "country", "state", "province", "county",
                  "region", "district"},
}
_HIGHWAY_ALLOWED = {"bus_stop", "rest_area", "services"}


def _is_blocked(tags: dict) -> bool:
    for key, blocked in _BLOCKLIST.items():
        val = tags.get(key)
        if val is None:
            continue
        if key == "highway":
            if val not in _HIGHWAY_ALLOWED:
                return True
        elif blocked == "ALL":
            return True
        elif val in blocked:
            return True
    # addr:* nodes are address data, not POIs
    if any(k.startswith("addr:") for k in tags):
        # only block if there's nothing else interesting
        poi_keys = {"amenity", "shop", "tourism", "leisure", "office", "craft",
                    "natural", "railway", "aeroway"}
        if not any(k in tags for k in poi_keys):
            return True
    return False


# ---------------------------------------------------------------------------
# PyOsmium handler
# ---------------------------------------------------------------------------
class _POIHandler(osmium.SimpleHandler):
    def __init__(self, bbox: BboxTuple = None, nodes_only: bool = False):
        super().__init__()
        self.records: list[dict] = []
        self._wkbfab = osmium.geom.WKBFactory()
        self._bbox = bbox
        self._nodes_only = nodes_only

    def _in_bbox(self, lon: float, lat: float) -> bool:
        if self._bbox is None:
            return True
        min_lon, min_lat, max_lon, max_lat = self._bbox
        return min_lon <= lon <= max_lon and min_lat <= lat <= max_lat

    def _make_record(self, osm_id: str, tags: dict, lon: float, lat: float) -> None:
        if not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
            return
        if not self._in_bbox(lon, lat):
            return
        name = tags.get("name") or tags.get("brand", "")
        if not name:
            return
        tier1, tier2 = classify_osm(tags)
        # Capture the primary tag as a raw category string for enrichment
        osm_category = next(
            (f"{k}={tags[k]}" for k in _KEY_PRIORITY if k in tags),
            None,
        )
        self.records.append({
            "osm_id":             f"osm_{osm_id}",
            "name":               name,
            "lon":                lon,
            "lat":                lat,
            "tier1":              tier1,
            "tier2":              tier2,
            "source":             "osm",
            "osm_category":       osm_category,
            "website":            tags.get("website") or tags.get("contact:website"),
            "phone":              tags.get("phone") or tags.get("contact:phone"),
            "opening_hours":      tags.get("opening_hours"),
            "geom_type":          osm_id.split("_")[0],
            "wikidata":           tags.get("wikidata"),
            "wikipedia":          tags.get("wikipedia"),
            "brand":              tags.get("brand"),
            "operator":           tags.get("operator"),
            "addr_street":        tags.get("addr:street"),
            "addr_house":         tags.get("addr:housenumber"),
            "addr_postcode":      tags.get("addr:postcode"),
            "social":             tags.get("contact:facebook") or tags.get("contact:instagram") or tags.get("facebook"),
            "wheelchair":         tags.get("wheelchair"),
            "cuisine":            tags.get("cuisine"),
        })

    def node(self, n):
        if not n.location.valid():
            return
        tags = {t.k: t.v for t in n.tags}
        if "name" not in tags and "brand" not in tags:
            return
        if _is_blocked(tags):
            return
        self._make_record(f"node_{n.id}", tags, n.location.lon, n.location.lat)

    def way(self, w):
        if self._nodes_only:
            return
        tags = {t.k: t.v for t in w.tags}
        if "name" not in tags and "brand" not in tags:
            return
        if _is_blocked(tags):
            return
        try:
            if w.is_closed():
                wkb = self._wkbfab.create_polygon(w)
            else:
                wkb = self._wkbfab.create_linestring(w)
            geom = wkb_loads(wkb, hex=True)
            c = geom.centroid
            self._make_record(f"way_{w.id}", tags, c.x, c.y)
        except Exception:
            pass

    def relation(self, r):
        if self._nodes_only:
            return
        tags = {t.k: t.v for t in r.tags}
        if "name" not in tags and "brand" not in tags:
            return
        if _is_blocked(tags):
            return
        if tags.get("type") not in ("multipolygon", "boundary"):
            return
        try:
            wkb = self._wkbfab.create_multipolygon(r)
            geom = wkb_loads(wkb, hex=True)
            c = geom.centroid
            self._make_record(f"rel_{r.id}", tags, c.x, c.y)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def extract_osm(
    pbf_path: str,
    bbox: BboxTuple = None,
    nodes_only: bool = False,
) -> pd.DataFrame:
    """Parse *pbf_path* and return a normalised DataFrame of OSM POIs.

    Args:
        pbf_path:   Path to an OSM PBF file.
        bbox:       Optional (min_lon, min_lat, max_lon, max_lat) spatial clip.
        nodes_only: If True, skip way/relation geometry entirely and parse
                    without building a node-location index.  Much faster for
                    city-level test runs; ~85% of POIs are nodes anyway.
                    Set False for production to capture building-footprint POIs.
    """
    log.info(f"Parsing OSM file: {pbf_path}")
    if bbox:
        log.info(f"  OSM bbox clip: lon [{bbox[0]}, {bbox[2]}]  lat [{bbox[1]}, {bbox[3]}]")
    if nodes_only:
        log.info("  nodes-only mode: way/relation geometry skipped (fast)")

    handler = _POIHandler(bbox=bbox, nodes_only=nodes_only)
    if nodes_only:
        # No location index needed — nodes carry their own coordinates
        handler.apply_file(pbf_path)
    else:
        handler.apply_file(pbf_path, locations=True, idx="flex_mem")
    log.info(f"  Raw OSM records: {len(handler.records)}")

    df = pd.DataFrame(handler.records)
    if df.empty:
        return df

    df = df.dropna(subset=["lon", "lat"])
    df = df[df["lon"].between(-180, 180) & df["lat"].between(-90, 90)]
    return df.reset_index(drop=True)


# ---------------------------------------------------------------------------
# Parallel extraction (one process per PBF file)
# ---------------------------------------------------------------------------

def _extract_worker(args: tuple) -> tuple:
    """Top-level worker function (must be importable for Windows 'spawn' context)."""
    pbf_path, bbox, nodes_only = args
    from pipeline.taxonomy.crosswalk import reset_misses, get_miss_report
    reset_misses()
    df = extract_osm(pbf_path, bbox=bbox, nodes_only=nodes_only)
    return df, get_miss_report()


def extract_osm_parallel(
    pbf_paths: list[str],
    bbox: BboxTuple = None,
    nodes_only: bool = False,
    workers: int | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Process multiple PBF files in parallel worker processes.

    Returns (merged_DataFrame, aggregated_miss_report).
    Uses one worker per CPU core (minus one for the main process).
    """
    import multiprocessing
    from collections import Counter
    from concurrent.futures import ProcessPoolExecutor

    n_workers = workers or min(len(pbf_paths), max(1, multiprocessing.cpu_count() - 1))
    log.info(f"  Parallel OSM extraction: {len(pbf_paths)} PBF(s) across {n_workers} worker(s)")

    all_dfs: list[pd.DataFrame] = []
    osm_misses: Counter = Counter()

    with ProcessPoolExecutor(max_workers=n_workers) as ex:
        for df, report in ex.map(
            _extract_worker,
            [(p, bbox, nodes_only) for p in pbf_paths],
        ):
            if not df.empty:
                all_dfs.append(df)
            for k, v in report.get("osm", {}).items():
                osm_misses[k] += v

    merged = pd.concat(all_dfs, ignore_index=True) if all_dfs else pd.DataFrame()
    log.info(f"  Total OSM records (all regions): {len(merged):,}")
    return merged, {"osm": dict(osm_misses.most_common()), "overture": {}}
