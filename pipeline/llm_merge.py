"""Merge LLM descriptions back into the tier GeoParquet files.

Joins output/descriptions/descriptions.parquet (id -> description)
into each tier parquet in output/geoparquet/, writing updated files
in-place (or to --out if specified).

Usage:
  python -m pipeline.llm_merge
  python -m pipeline.llm_merge --descriptions output/descriptions/descriptions.parquet
                                --geoparquet   output/geoparquet
                                --out          output/geoparquet_described
"""

import argparse
import logging
from pathlib import Path

import geopandas as gpd
import pandas as pd

log = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-7s  %(message)s", datefmt="%H:%M:%S")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--descriptions", default="output/descriptions/descriptions.parquet")
    parser.add_argument("--geoparquet",   default="output/geoparquet")
    parser.add_argument("--out",          default=None,
                        help="Output dir. Defaults to --geoparquet (in-place update).")
    args = parser.parse_args()

    desc_path = Path(args.descriptions)
    gp_dir    = Path(args.geoparquet)
    out_dir   = Path(args.out) if args.out else gp_dir

    if not desc_path.exists():
        log.error(f"Descriptions file not found: {desc_path}")
        return

    out_dir.mkdir(parents=True, exist_ok=True)

    log.info(f"Loading descriptions from {desc_path}…")
    desc_df = pd.read_parquet(desc_path)[["id", "description"]]
    desc_df = desc_df[desc_df["description"].notna() & (desc_df["description"] != "")]
    log.info(f"  {len(desc_df):,} descriptions loaded.")

    for pq_file in sorted(gp_dir.glob("*.parquet")):
        log.info(f"Merging {pq_file.name}…")
        gdf = gpd.read_parquet(pq_file)

        # Drop old description column if present
        if "description" in gdf.columns:
            gdf = gdf.drop(columns=["description"])

        gdf = gdf.merge(desc_df, on="id", how="left")
        covered = gdf["description"].notna().sum()
        log.info(f"  {covered:,}/{len(gdf):,} POIs have descriptions.")

        out_path = out_dir / pq_file.name
        gdf.to_parquet(out_path, index=False)
        log.info(f"  Written → {out_path}")

    log.info("Merge complete.")


if __name__ == "__main__":
    main()
