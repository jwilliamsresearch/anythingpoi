"""Beacon merge — produce the final unified dataset.

Merges Aurora core GeoParquets with all Beacon enrichments (admin hierarchy,
density, transport, elevation, opening hours, Wikidata) and LLM descriptions
into a single, release-ready set of GeoParquet files.

Optionally builds a FAISS vector index from the embeddings parquet for
immediate semantic search.

Output layout
─────────────
  output/{region}/beacon/
    {Tier1}.parquet            ← A + B (all columns + LLM description)
    embeddings.parquet          ← C (id, embedding) — separate due to size
    beacon.faiss                ← FAISS IVF index for semantic search
    beacon_ids.parquet          ← FAISS row order → POI id mapping
    MANIFEST.json               ← column catalogue + coverage stats

Usage
─────
  # Full merge + FAISS index
  python -m pipeline.beacon_merge --region-dir output/toronto

  # Merge only (skip FAISS — no embeddings yet)
  python -m pipeline.beacon_merge --region-dir output/toronto --no-faiss

  # Dry run — print coverage stats, don't write
  python -m pipeline.beacon_merge --region-dir output/toronto --dry-run
"""

import argparse
import json
import logging
import os
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd

log = logging.getLogger(__name__)

# ── Enrichment column specs ───────────────────────────────────────────────────
# (parquet_stem, columns_to_keep, rename_map)
ENRICHMENTS: list[tuple[str, list[str], dict[str, str]]] = [
    ("wikidata",       ["id", "wd_label", "wd_description"],                     {}),
    ("admin_hierarchy",["id", "country", "region", "district", "locality"],      {}),
    ("density",        ["id", "area_type", "poi_density", "cell_poi_count"],      {}),
    ("transport",      ["id", "stop_name", "stop_type", "distance_m"],
                       {"distance_m": "stop_distance_m"}),
    ("elevation",      ["id", "elevation_m"],                                     {}),
    ("opening_hours",  ["id", "opens_at", "closes_at", "open_days_count", "is_24h"], {}),
    ("llm_descriptions", ["id", "description"],                                   {}),
]

# Columns to drop from the core before merging (internal pipeline fields)
DROP_CORE_COLS = {"lat", "lon", "h3_index"}


# ── Helpers ───────────────────────────────────────────────────────────────────

def load_enrichment(enrich_dir: Path, stem: str,
                    cols: list[str], rename: dict[str, str]) -> pd.DataFrame | None:
    path = enrich_dir / f"{stem}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    available = [c for c in cols if c in df.columns]
    df = df[available].copy()
    if rename:
        df = df.rename(columns={k: v for k, v in rename.items() if k in df.columns})
    return df


def coverage(df: pd.DataFrame, col: str) -> str:
    n = df[col].notna().sum()
    return f"{n:,}/{len(df):,} ({100*n/max(len(df),1):.1f}%)"


# ── Main merge ────────────────────────────────────────────────────────────────

def merge_region(region_dir: Path, dry_run: bool = False) -> Path | None:
    gp_dir     = region_dir / "geoparquet"
    enrich_dir = region_dir / "enrichments"
    beacon_dir = region_dir / "beacon"

    if not gp_dir.exists():
        log.error(f"No geoparquet directory: {gp_dir}")
        return None

    if not dry_run:
        beacon_dir.mkdir(parents=True, exist_ok=True)

    # ── Load all enrichments once ─────────────────────────────────────────────
    log.info("Loading enrichments…")
    enrichment_dfs: list[pd.DataFrame] = []
    coverage_stats: dict[str, str] = {}

    for stem, cols, rename in ENRICHMENTS:
        df = load_enrichment(enrich_dir, stem, cols, rename)
        if df is not None and len(df) > 0:
            enrichment_dfs.append(df)
            log.info(f"  {stem:<20} {len(df):,} rows")
        else:
            log.info(f"  {stem:<20} not found — skipping")

    # ── Process each tier parquet ─────────────────────────────────────────────
    pq_files = sorted(gp_dir.glob("*.parquet"))
    log.info(f"\nMerging {len(pq_files)} tier parquets…")

    total_rows = total_with_desc = 0

    for pq_file in pq_files:
        gdf = gpd.read_parquet(pq_file)

        # Drop internal columns not meant for release
        drop = [c for c in DROP_CORE_COLS if c in gdf.columns]
        if drop:
            gdf = gdf.drop(columns=drop)

        # Drop any existing enrichment columns (idempotent re-runs)
        for _, cols, rename in ENRICHMENTS:
            merged_cols = [rename.get(c, c) for c in cols if c != "id"]
            drop_old = [c for c in merged_cols if c in gdf.columns]
            if drop_old:
                gdf = gdf.drop(columns=drop_old)

        # Sequential left-joins on id
        for edf in enrichment_dfs:
            gdf = gdf.merge(edf, on="id", how="left")

        total_rows       += len(gdf)
        total_with_desc  += gdf["description"].notna().sum() if "description" in gdf.columns else 0

        # Accumulate counts for global coverage stats
        for col in ("description", "wd_description", "locality", "area_type",
                    "stop_name", "elevation_m", "opens_at"):
            if col in gdf.columns:
                n = int(gdf[col].notna().sum())
                prev_n, prev_total = coverage_stats.get(col, (0, 0))
                coverage_stats[col] = (prev_n + n, prev_total + len(gdf))

        if dry_run:
            log.info(f"  [dry] {pq_file.name}: {len(gdf):,} rows, {len(gdf.columns)} cols")
        else:
            out_path = beacon_dir / pq_file.name
            gdf.to_parquet(out_path, index=False)
            log.info(f"  {pq_file.name}: {len(gdf):,} rows, "
                     f"{len(gdf.columns)} cols → {out_path.name}")

    if dry_run:
        log.info(f"\n[dry] Total: {total_rows:,} rows, "
                 f"{total_with_desc:,} with descriptions")
        log.info("Coverage stats:")
        for col, stat in coverage_stats.items():
            n, t = stat
        log.info(f"  {col:<22} {n:>7,}/{t:,} ({100*n/max(t,1):.1f}%)")
        return None

    # ── Write manifest ────────────────────────────────────────────────────────
    manifest = {
        "region":         region_dir.name,
        "tier_files":     len(pq_files),
        "total_pois":     total_rows,
        "pois_described": total_with_desc,
        "coverage":       {k: f"{n:,}/{t:,} ({100*n/max(t,1):.1f}%)"
                           for k, (n, t) in coverage_stats.items()},
        "enrichments":    [e[0] for e in ENRICHMENTS
                           if any(e[0] in str(d) or True
                                  for d in enrichment_dfs)],
        "columns": {
            "core":        "id, geometry, name, tier1, tier2, sources, "
                           "confidence_score, osm_id, overture_id, …",
            "enrichment":  "wd_label, wd_description, region, district, locality, "
                           "area_type, poi_density, stop_name, stop_distance_m, "
                           "elevation_m, opens_at, closes_at, open_days_count, is_24h",
            "description": "description (LLM, ~3 sentences, semantic-search optimised)",
        },
    }
    manifest_path = beacon_dir / "MANIFEST.json"
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)
    log.info(f"\nManifest written: {manifest_path}")
    log.info(f"Total: {total_rows:,} POIs  |  {total_with_desc:,} with descriptions")

    return beacon_dir


# ── FAISS index ───────────────────────────────────────────────────────────────

def build_faiss_index(beacon_dir: Path) -> None:
    emb_path = beacon_dir.parent / "enrichments" / "embeddings.parquet"
    if not emb_path.exists():
        log.warning(f"No embeddings parquet found at {emb_path} — skipping FAISS build.")
        return

    try:
        import faiss
        import numpy as np
    except ImportError:
        log.error("pip install faiss-cpu to build the FAISS index.")
        return

    log.info(f"Building FAISS index from {emb_path}…")
    df = pd.read_parquet(emb_path)
    if "embedding" not in df.columns:
        log.error("'embedding' column not found in embeddings parquet.")
        return

    ids  = df["id"].values
    vecs = np.array(df["embedding"].tolist(), dtype=np.float32)
    dim  = vecs.shape[1]
    n    = len(vecs)

    # L2-normalise for cosine similarity via inner product search
    faiss.normalize_L2(vecs)

    # IVF index: fast approximate search
    # nlist: number of Voronoi cells — sqrt(n) is a good default
    nlist = max(64, min(4096, int(n ** 0.5)))
    quantiser = faiss.IndexFlatIP(dim)
    index = faiss.IndexIVFFlat(quantiser, dim, nlist, faiss.METRIC_INNER_PRODUCT)

    log.info(f"  Training IVF index: dim={dim}, n={n:,}, nlist={nlist}…")
    index.train(vecs)
    index.add(vecs)
    index.nprobe = min(64, nlist)   # probe 64 cells at query time

    index_path = beacon_dir / "beacon.faiss"
    faiss.write_index(index, str(index_path))
    log.info(f"  FAISS index written: {index_path} ({os.path.getsize(index_path)//1024:,} KB)")

    # Save id order so query results can be mapped back to POI ids
    id_path = beacon_dir / "beacon_ids.parquet"
    pd.DataFrame({"id": ids}).to_parquet(id_path, index=False)
    log.info(f"  ID mapping written: {id_path}")

    # Also copy embeddings into beacon/ for release
    import shutil
    out_emb = beacon_dir / "embeddings.parquet"
    shutil.copy2(emb_path, out_emb)
    log.info(f"  Embeddings parquet copied to beacon/")


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Produce Beacon release GeoParquets.")
    parser.add_argument("--region-dir", required=True,
                        help="Region output directory, e.g. output/toronto")
    parser.add_argument("--no-faiss",  action="store_true",
                        help="Skip FAISS index build even if embeddings exist.")
    parser.add_argument("--dry-run",   action="store_true",
                        help="Print coverage stats without writing anything.")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s  %(message)s",
        datefmt="%H:%M:%S",
    )

    region_dir = Path(args.region_dir)
    if not region_dir.exists():
        log.error(f"Region directory not found: {region_dir}")
        sys.exit(1)

    beacon_dir = merge_region(region_dir, dry_run=args.dry_run)

    if beacon_dir and not args.no_faiss:
        build_faiss_index(beacon_dir)

    if beacon_dir:
        log.info(f"\nBeacon dataset ready: {beacon_dir}")


if __name__ == "__main__":
    main()
