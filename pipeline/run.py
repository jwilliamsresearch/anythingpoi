"""AnythingPOI pipeline entry point.

Usage examples
──────────────
# Toronto test (fast — download Ontario PBF once, reuse for region runs)
  python -m pipeline.run --osm ontario-latest.osm.pbf --region toronto --out output/toronto

# Full Canada run
  python -m pipeline.run --osm canada-latest.osm.pbf --region canada --out output/canada

# United Kingdom
  python -m pipeline.run --osm great-britain-latest.osm.pbf --region uk --out output/uk

# Custom bounding box
  python -m pipeline.run --osm myfile.osm.pbf --bbox "-79.64,43.58,-79.11,43.86" --out output/custom

OSM PBF sources (Geofabrik):
  Ontario  → https://download.geofabrik.de/north-america/canada/ontario-latest.osm.pbf
  Canada   → https://download.geofabrik.de/north-america/canada-latest.osm.pbf
  GB       → https://download.geofabrik.de/europe/great-britain-latest.osm.pbf
"""

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import time

BboxTuple = tuple[float, float, float, float] | None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# (min_lon, min_lat, max_lon, max_lat)
REGION_PRESETS: dict[str, tuple[float, float, float, float]] = {
    "toronto": (-79.64, 43.58, -79.11, 43.86),
    "ontario": (-95.16, 41.66, -74.31, 56.86),
    "canada":  (-141.0,  41.7, -52.6,  83.1),
    "uk":      (  -8.18, 49.87,  1.77, 60.86),
    "turkey":  (  25.66, 35.81, 44.82, 42.11),
    "australia": (112.92, -43.66, 153.64, -10.05),
    "netherlands": ( 3.36, 50.75,  7.23, 53.56),
    "germany": ( 5.86, 47.27, 15.04, 55.05),
}


def _prefilter_pbf(osm_path: str, bbox: tuple, pbf_dir: str, osmconvert_exe: str | None = None) -> tuple[str, bool]:
    """Clip a large PBF to bbox before parsing, drastically reducing parse time.

    The clipped file is cached in *pbf_dir* with a bbox-stamped name so
    re-runs skip osmconvert entirely (22s → 0s for Toronto on re-runs).

    Tries tools in order:
      1. osmconvert  — Windows-friendly single exe (wiki.openstreetmap.org/wiki/Osmconvert)
      2. osmium      — Linux/Mac (osmcode.org/osmium-tool)
      3. Neither     — falls back to in-handler bbox clip (slow on large files)

    Returns (path_to_use, was_clipped).
    """
    min_lon, min_lat, max_lon, max_lat = bbox

    # Stable cache filename: <source_stem>_<bbox>_clipped.osm.pbf in pbf_dir
    base = os.path.splitext(os.path.basename(osm_path))[0]
    bbox_tag = (
        f"{min_lon}_{min_lat}_{max_lon}_{max_lat}"
        .replace("-", "n").replace(".", "p")
    )
    os.makedirs(pbf_dir, exist_ok=True)
    clipped_path = os.path.join(pbf_dir, f"{base}_{bbox_tag}_clipped.osm.pbf")

    # ── Cache hit ───────────────────────────────────────────────────────
    if os.path.isfile(clipped_path):
        size_mb = os.path.getsize(clipped_path) / 1024 / 1024
        log.info(f"  Re-using cached clip: {clipped_path} ({size_mb:.1f} MB)")
        return clipped_path, True

    t = time.perf_counter()

    # ── osmconvert (preferred on Windows) ──────────────────────────────
    _osmconvert = (
        osmconvert_exe
        or shutil.which("osmconvert")
        or shutil.which("osmconvert.exe")
    )
    if _osmconvert and os.path.isfile(_osmconvert):
        exe = _osmconvert
    elif _osmconvert:
        exe = _osmconvert  # rely on PATH resolution
    else:
        exe = None

    if exe:
        bbox_str = f"{min_lon},{min_lat},{max_lon},{max_lat}"
        log.info(f"  osmconvert: clipping to {bbox_str} ...")
        result = subprocess.run(
            [exe, osm_path, f"-b={bbox_str}", "--complete-ways",
             f"-o={clipped_path}"],
            capture_output=True, text=True,
        )
        if result.returncode == 0 and os.path.isfile(clipped_path):
            size_mb = os.path.getsize(clipped_path) / 1024 / 1024
            log.info(f"  Pre-clip done: {size_mb:.1f} MB  ({time.perf_counter()-t:.1f}s)  → cached at {clipped_path}")
            return clipped_path, True
        log.warning(f"  osmconvert failed: {result.stderr.strip()} — trying osmium")

    # ── osmium (Linux / Mac) ────────────────────────────────────────────
    if shutil.which("osmium"):
        bbox_str = f"{min_lon},{min_lat},{max_lon},{max_lat}"
        log.info(f"  osmium extract: clipping to {bbox_str} ...")
        result = subprocess.run(
            ["osmium", "extract", "--bbox", bbox_str, osm_path,
             "-o", clipped_path, "--overwrite"],
            capture_output=True, text=True,
        )
        if result.returncode == 0 and os.path.isfile(clipped_path):
            size_mb = os.path.getsize(clipped_path) / 1024 / 1024
            log.info(f"  Pre-clip done: {size_mb:.1f} MB  ({time.perf_counter()-t:.1f}s)  → cached at {clipped_path}")
            return clipped_path, True
        log.warning(f"  osmium failed: {result.stderr.strip()}")

    # ── No clip tool available ──────────────────────────────────────────
    log.info(
        "  No pre-clip tool found — using in-handler bbox filter (slow on large PBFs).\n"
        "  For fast city/region runs, download osmconvert.exe from:\n"
        "  https://wiki.openstreetmap.org/wiki/Osmconvert\n"
        "  and place it anywhere on your PATH."
    )
    return osm_path, False



def _step(label: str) -> float:
    log.info(f"{'─' * 60}")
    log.info(f"  {label}")
    log.info(f"{'─' * 60}")
    return time.perf_counter()


def _save_miss_report(report: dict, out_dir: str) -> None:
    """Write unclassified_report.json and print top misses to the log."""
    path = os.path.join(out_dir, "unclassified_report.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    osm_total = sum(report["osm"].values())
    ov_total  = sum(report["overture"].values())

    log.info(f"{'─' * 60}")
    log.info(f"  Unclassified tags (top 20 by count) — full report: {path}")
    log.info(f"  OSM misses: {osm_total:,} POIs across {len(report['osm'])} unique tags")
    for tag, count in list(report["osm"].items())[:20]:
        log.info(f"    {count:>6,}  {tag}")
    log.info(f"  Overture misses: {ov_total:,} POIs across {len(report['overture'])} unique categories")
    for cat, count in list(report["overture"].items())[:20]:
        log.info(f"    {count:>6,}  {cat}")


def main():
    parser = argparse.ArgumentParser(description="Run the AnythingPOI data pipeline.")
    parser.add_argument(
        "--osm", nargs="*", default=None,
        help=(
            "One or more OSM PBF files to process.  "
            "If omitted, the pipeline auto-downloads the correct Geofabrik "
            "sub-region extracts for the chosen --region into --pbf-dir."
        ),
    )
    parser.add_argument(
        "--pbf-dir", default="pbf",
        help="Directory for cached PBF downloads (default: ./pbf).",
    )
    parser.add_argument(
        "--out", default="output",
        help="Directory for all outputs (default: ./output).",
    )

    bbox_group = parser.add_mutually_exclusive_group(required=True)
    bbox_group.add_argument(
        "--region", choices=list(REGION_PRESETS),
        help="Named region preset: toronto | canada | uk",
    )
    bbox_group.add_argument(
        "--bbox",
        metavar="min_lon,min_lat,max_lon,max_lat",
        help="Custom bounding box as four comma-separated floats.",
    )

    parser.add_argument(
        "--nodes-only", action="store_true",
        help=(
            "Parse OSM nodes only — skip way/relation geometry. "
            "Drops parse time from 15+ min to ~1 min on a large PBF. "
            "Use for test runs; omit for production (ways add ~15%% more POIs)."
        ),
    )
    parser.add_argument(
        "--skip-overture", action="store_true",
        help="Skip Overture ingest (offline/OSM-only test mode).",
    )
    parser.add_argument(
        "--osmconvert", default=None,
        metavar="PATH",
        help="Explicit path to osmconvert executable (e.g. C:/tools/osmconvert64-0.8.8p.exe). "
             "If omitted, the pipeline searches PATH for 'osmconvert' or 'osmconvert.exe'.",
    )
    parser.add_argument(
        "--overture-s3", default=None,
        help="Override the default Overture S3 release path.",
    )
    args = parser.parse_args()

    # Resolve bounding box
    if args.region:
        bbox = REGION_PRESETS[args.region]
        log.info(f"Region preset: {args.region}  bbox={bbox}")
    else:
        try:
            parts = [float(x) for x in args.bbox.split(",")]
            assert len(parts) == 4
            bbox = tuple(parts)
        except Exception:
            log.error("--bbox must be four comma-separated floats: min_lon,min_lat,max_lon,max_lat")
            sys.exit(1)

    os.makedirs(args.out, exist_ok=True)

    from pipeline.taxonomy.crosswalk import reset_misses, get_miss_report
    reset_misses()

    pipeline_start = time.perf_counter()

    # ------------------------------------------------------------------
    # Step 1a: Resolve PBF source(s) — download if needed
    # ------------------------------------------------------------------
    import pandas as pd
    from pipeline.ingest.osm import extract_osm, extract_osm_parallel
    from pipeline.ingest.download import ensure_region_pbfs, REGION_PBFS
    from pipeline.conflate.block import assign_h3

    t = _step("Step 1a: OSM ingest")

    if args.osm:
        pbf_paths = args.osm
        for p in pbf_paths:
            if not os.path.isfile(p):
                log.error(f"OSM file not found: {p}")
                sys.exit(1)
    elif args.region and args.region in REGION_PBFS:
        log.info(f"  Auto-downloading PBFs for region '{args.region}' into {args.pbf_dir}/")
        pbf_paths = ensure_region_pbfs(args.region, args.pbf_dir)
    else:
        log.error("Provide --osm <file(s)> or use --region with a known region for auto-download.")
        sys.exit(1)

    osm_misses_extra: dict | None = None

    if len(pbf_paths) == 1:
        osm_pbf, was_clipped = _prefilter_pbf(pbf_paths[0], bbox, args.pbf_dir, args.osmconvert)
        osm_df = extract_osm(
            osm_pbf,
            bbox=None if was_clipped else bbox,
            nodes_only=args.nodes_only,
        )
    else:
        # Parallel: bbox filter kept loose — each province PBF is already scoped
        osm_df, osm_misses_extra = extract_osm_parallel(
            pbf_paths,
            bbox=bbox,
            nodes_only=args.nodes_only,
        )

    log.info(f"  OSM POIs extracted: {len(osm_df):,}  ({time.perf_counter()-t:.1f}s)")

    if args.skip_overture:
        log.warning("Skipping Overture ingest (--skip-overture flag set).")
        overture_df = pd.DataFrame(columns=osm_df.columns)
    else:
        from pipeline.ingest.overture import fetch_overture
        s3_kwargs = {"s3_path": args.overture_s3} if args.overture_s3 else {}

        t = _step("Step 1b: Overture ingest")
        overture_df = fetch_overture(
            bbox=bbox,
            region=args.region,
            **s3_kwargs,
        )
        log.info(f"  Overture POIs fetched: {len(overture_df):,}  ({time.perf_counter()-t:.1f}s)")

    # ------------------------------------------------------------------
    # Step 2: Spatial blocking
    # ------------------------------------------------------------------
    t = _step("Step 2: Spatial blocking (H3 resolution 11)")
    osm_df      = assign_h3(osm_df)
    overture_df = assign_h3(overture_df) if not overture_df.empty else overture_df
    log.info(f"  H3 indices assigned  ({time.perf_counter()-t:.1f}s)")

    # ------------------------------------------------------------------
    # Step 3: Conflation
    # ------------------------------------------------------------------
    t = _step("Step 3: Conflation (distance + category + Jaro-Winkler)")
    from pipeline.conflate.match import conflate
    merged_df = conflate(osm_df, overture_df)
    log.info(f"  Merged POIs: {len(merged_df):,}  ({time.perf_counter()-t:.1f}s)")

    # ------------------------------------------------------------------
    # Step 4: Confidence scoring
    # ------------------------------------------------------------------
    t = _step("Step 4: Confidence scoring")
    from pipeline.conflate.score import compute_confidence
    merged_df = compute_confidence(merged_df)
    dual_source = (merged_df["sources"].apply(len) >= 2).sum()
    log.info(
        f"  Dual-source POIs: {dual_source:,}  "
        f"| Mean confidence: {merged_df['confidence_score'].mean():.3f}  "
        f"({time.perf_counter()-t:.1f}s)"
    )

    # ------------------------------------------------------------------
    # Step 5: Unclassified miss report
    # ------------------------------------------------------------------
    _step("Step 5: Unclassified category report")
    miss_report = get_miss_report()
    # Merge in any misses collected by parallel worker processes
    if osm_misses_extra:
        from collections import Counter
        merged_osm = Counter(miss_report["osm"])
        merged_osm.update(osm_misses_extra.get("osm", {}))
        miss_report["osm"] = dict(merged_osm.most_common())
    _save_miss_report(miss_report, args.out)

    # ------------------------------------------------------------------
    # Step 6: Output
    # ------------------------------------------------------------------
    t = _step("Step 6a: GeoParquet output")
    from pipeline.output.geoparquet import write_geoparquet
    write_geoparquet(merged_df, args.out)
    log.info(f"  GeoParquet written  ({time.perf_counter()-t:.1f}s)")

    t = _step("Step 6b: PMTiles generation")
    from pipeline.output.pmtiles import generate_pmtiles
    generate_pmtiles(merged_df, args.out)
    log.info(f"  PMTiles step complete  ({time.perf_counter()-t:.1f}s)")

    # ------------------------------------------------------------------
    # Done
    # ------------------------------------------------------------------
    total = time.perf_counter() - pipeline_start
    log.info(f"{'═' * 60}")
    log.info(f"  Pipeline complete in {total:.1f}s — {len(merged_df):,} POIs")
    log.info(f"  Output directory: {os.path.abspath(args.out)}")
    log.info(f"{'═' * 60}")


if __name__ == "__main__":
    main()
