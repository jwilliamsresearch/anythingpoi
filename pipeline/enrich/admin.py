"""Admin hierarchy enrichment — country, region, district, locality per POI.

Fast path (default): extract admin boundary polygons directly from the region's
OSM PBF file that was already downloaded for the pipeline run, then do a single
in-memory spatial join.  Zero network calls.  Processes millions of POIs in < 1 min.

Slow path (fallback): public Nominatim reverse geocoding (1 req/s — impractical
for datasets > ~5k rows; use only for spot-checks or with a local Nominatim).

Usage:
  python -m pipeline.enrich_run --region-dir output/toronto --run admin
  python -m pipeline.enrich_run --region-dir output/toronto --run admin --force
"""

from __future__ import annotations

import logging
import os
import time
import urllib.parse
import urllib.request
import json
from pathlib import Path

import pandas as pd

from pipeline.enrich.base import EnrichmentBase

log = logging.getLogger(__name__)

# ── OSM admin level mapping ───────────────────────────────────────────────────
# These vary by country but cover the common cases well enough
LEVEL_COUNTRY  = {2}
LEVEL_REGION   = {4, 3}          # state / province / region
LEVEL_DISTRICT = {6, 5}          # county / district / metropolitan area
LEVEL_LOCALITY = {8, 7, 9, 10}   # city / town / village / suburb

# ── PBF search paths (relative to repo root) ──────────────────────────────────
PBF_SEARCH_DIRS = ["pbf"]

# Sub-region → parent PBF name fragments to try when no exact match found
REGION_ALIASES: dict[str, list[str]] = {
    "toronto": ["ontario", "canada"],
    "london":  ["great-britain", "england", "uk"],
    "berlin":  ["germany"],
}


def _find_pbf(region: str) -> str | None:
    """Locate the best PBF for admin boundary extraction.

    Admin boundaries are OSM relations whose member ways often extend far outside
    any clipped bbox — clipped PBFs drop those members and yield 0 polygons.
    We therefore prefer the FULL (unclipped) PBF and fall back to parent region
    aliases (e.g. toronto → ontario → canada).
    """
    search_terms = [region.lower()] + REGION_ALIASES.get(region.lower(), [])

    for d in PBF_SEARCH_DIRS:
        if not os.path.isdir(d):
            continue
        pbf_files = [f for f in os.listdir(d)
                     if f.endswith(".pbf") and "grid" not in f]

        for term in search_terms:
            # Exclude clipped files — their relations are incomplete
            full_matches = [f for f in pbf_files
                            if term in f.lower() and "clipped" not in f.lower()]
            if full_matches:
                # Prefer the smallest full PBF (e.g. ontario over canada)
                best = min(full_matches,
                           key=lambda f: os.path.getsize(os.path.join(d, f)))
                return os.path.join(d, best)
    return None


def _make_boundary_pbf(source_pbf: str, bbox: tuple[float, float, float, float],
                       out_pbf: str) -> bool:
    """Use osmconvert to clip source_pbf to bbox with --complete-boundaries.

    This preserves all relation members needed for admin polygon assembly even
    if those members extend outside the bbox. Returns True on success.
    """
    import subprocess
    osmconvert = os.path.join(os.path.dirname(__file__), "..", "..", "osmconvert.exe")
    osmconvert = os.path.normpath(osmconvert)
    if not os.path.isfile(osmconvert):
        return False
    w, s, e, n = bbox
    cmd = [
        osmconvert, source_pbf,
        f"-b={w},{s},{e},{n}",
        "--complete-boundaries",
        f"-o={out_pbf}",
    ]
    log.info(f"  osmconvert: clipping {os.path.basename(source_pbf)} with --complete-boundaries…")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        log.warning(f"  osmconvert failed: {result.stderr[:200]}")
        return False
    size_mb = os.path.getsize(out_pbf) / 1_048_576
    log.info(f"  Clipped boundary PBF: {out_pbf} ({size_mb:.0f} MB)")
    return True


def _extract_admin_from_pbf(pbf_path: str,
                             bbox: tuple[float, float, float, float] | None = None,
                             cache_dir: str | None = None) -> "gpd.GeoDataFrame":
    """Extract admin boundary polygons using osmium FileProcessor with area assembly.

    Admin boundaries are OSM multipolygon relations. Correctly assembling them
    requires osmium's area builder (FileProcessor.with_areas()), NOT the simple
    relation() callback — the latter cannot resolve member way geometries.

    If *bbox* and *cache_dir* are provided, a boundary-complete clip is created
    first with osmconvert so we iterate a small file rather than a full-country PBF.
    """
    import geopandas as gpd
    import osmium
    from shapely.wkb import loads as wkb_loads

    all_levels = LEVEL_COUNTRY | LEVEL_REGION | LEVEL_DISTRICT | LEVEL_LOCALITY
    fab = osmium.geom.WKBFactory()
    records: list[dict] = []

    # ── Optionally pre-clip for speed ─────────────────────────────────────────
    work_pbf = pbf_path
    if bbox and cache_dir:
        clipped = os.path.join(cache_dir, "admin_boundaries.osm.pbf")
        if not os.path.isfile(clipped):
            ok = _make_boundary_pbf(pbf_path, bbox, clipped)
            if not ok:
                clipped = pbf_path   # fall back to full file
        else:
            log.info(f"  Using cached boundary clip: {clipped}")
        work_pbf = clipped

    log.info(f"  Extracting admin boundaries from {os.path.basename(work_pbf)}…")

    def _handle_area(a) -> None:
        tags = {t.k: t.v for t in a.tags}
        if tags.get("boundary") != "administrative":
            return
        try:
            level = int(tags.get("admin_level", 0))
        except ValueError:
            return
        if level not in all_levels:
            return
        try:
            wkb = fab.create_multipolygon(a)
            geom = wkb_loads(wkb, hex=True)
            records.append({
                "name":     tags.get("name:en") or tags.get("name", ""),
                "level":    level,
                "geometry": geom,
            })
        except Exception:
            pass

    # FileProcessor.with_areas() uses osmium's AreaManager for proper assembly
    fp = osmium.FileProcessor(work_pbf).with_locations().with_areas()
    for item in fp:
        if isinstance(item, osmium.osm.Area):
            _handle_area(item)

    log.info(f"  {len(records):,} admin polygons extracted.")
    if not records:
        return gpd.GeoDataFrame(columns=["name", "level", "geometry"])
    return gpd.GeoDataFrame(records, crs="EPSG:4326")


def _levels_to_hierarchy(rows_by_level: dict[int, str]) -> dict:
    """Map admin level → hierarchy field."""
    def first(levels):
        for lvl in levels:
            if lvl in rows_by_level:
                return rows_by_level[lvl]
        return None

    return {
        "country":  first(LEVEL_COUNTRY),
        "region":   first(LEVEL_REGION),
        "district": first(LEVEL_DISTRICT),
        "locality": first(LEVEL_LOCALITY),
    }


def _spatial_join_admin(poi_gdf: "gpd.GeoDataFrame",
                        admin_gdf: "gpd.GeoDataFrame") -> pd.DataFrame:
    """Spatial join POIs → admin polygons, returning one admin row per POI id."""
    import geopandas as gpd

    joined = gpd.sjoin(poi_gdf[["id", "geometry"]], admin_gdf,
                       how="left", predicate="within")

    rows: list[dict] = []
    for poi_id, grp in joined.groupby("id"):
        by_level = {int(row.level): row["name"]
                    for _, row in grp.iterrows()
                    if pd.notna(row.get("level")) and pd.notna(row.get("name"))}
        rows.append({"id": poi_id, **_levels_to_hierarchy(by_level)})
    return pd.DataFrame(rows)


# ── Nominatim fallback ────────────────────────────────────────────────────────

NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
NOMINATIM_UA  = "AnythingPOI-Beacon/0.2 (anythingpoi.com)"


def _reverse_geocode(lat: float, lon: float) -> dict:
    params = urllib.parse.urlencode({
        "lat": lat, "lon": lon, "format": "json",
        "zoom": 10, "addressdetails": 1,
    })
    req = urllib.request.Request(
        f"{NOMINATIM_URL}?{params}", headers={"User-Agent": NOMINATIM_UA}
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read())
    addr = data.get("address", {})
    return {
        "country":  addr.get("country"),
        "region":   addr.get("state") or addr.get("province") or addr.get("county"),
        "district": addr.get("county") or addr.get("city_district") or addr.get("borough"),
        "locality": addr.get("city") or addr.get("town") or addr.get("village") or addr.get("suburb"),
    }


# ── Enrichment class ──────────────────────────────────────────────────────────

class AdminHierarchyEnrichment(EnrichmentBase):
    NAME        = "admin_hierarchy"
    DESCRIPTION = "Country, region, district, locality via OSM PBF spatial join (fast) or Nominatim fallback."
    COLUMNS     = ["country", "region", "district", "locality"]

    def __init__(self, sample: int | None = None, pbf_path: str | None = None) -> None:
        self._sample   = sample
        self._pbf_path = pbf_path  # explicit override; auto-detected otherwise

    def enrich(self, core_df: pd.DataFrame, enrich_dir: Path) -> pd.DataFrame:
        import geopandas as gpd
        from shapely.geometry import Point

        df = core_df[["id", "lat", "lon"]].dropna(subset=["lat", "lon"]).copy()
        if self._sample:
            df = df.head(self._sample)

        # ── Try PBF fast path ─────────────────────────────────────────────────
        region_name = enrich_dir.parent.name   # e.g. "toronto" from output/toronto/enrichments
        pbf = self._pbf_path or _find_pbf(region_name)

        if pbf:
            log.info(f"  PBF found: {pbf}  — using fast offline spatial join")
            try:
                # Compute POI bbox for osmconvert pre-clip
                bbox = (df.lon.min(), df.lat.min(), df.lon.max(), df.lat.max())
                cache_dir = str(enrich_dir)
                admin_gdf = _extract_admin_from_pbf(pbf, bbox=bbox, cache_dir=cache_dir)
                if not admin_gdf.empty:
                    poi_gdf = gpd.GeoDataFrame(
                        df,
                        geometry=[Point(r.lon, r.lat) for r in df.itertuples()],
                        crs="EPSG:4326",
                    )
                    log.info(f"  Spatial joining {len(poi_gdf):,} POIs → {len(admin_gdf):,} admin polygons…")
                    result = _spatial_join_admin(poi_gdf, admin_gdf)
                    log.info(f"  {len(result):,} admin records produced.")
                    return result
                log.warning("  No admin polygons found in PBF — falling back to Nominatim.")
            except Exception as exc:
                log.warning(f"  PBF admin extraction failed: {exc} — falling back to Nominatim.")
        else:
            log.warning(f"  No PBF found for region '{region_name}' — falling back to Nominatim.")

        # ── Nominatim fallback ────────────────────────────────────────────────
        if len(df) > 5_000:
            log.warning(
                f"  Nominatim fallback for {len(df):,} POIs will take ~{len(df)//3600:.0f}h. "
                "Provide --pbf-path or place the PBF in the pbf/ directory."
            )
        rows: list[dict] = []
        for i, poi in enumerate(df.itertuples(index=False)):
            try:
                rows.append({"id": poi.id, **_reverse_geocode(poi.lat, poi.lon)})
            except Exception as exc:
                log.debug(f"  Nominatim failed [{poi.id}]: {exc}")
            time.sleep(1.05)
            if i % 500 == 0 and i > 0:
                log.info(f"  … {i:,}/{len(df):,} geocoded")

        log.info(f"  {len(rows):,} admin hierarchy records retrieved (Nominatim).")
        return pd.DataFrame(rows, columns=["id"] + self.COLUMNS)
