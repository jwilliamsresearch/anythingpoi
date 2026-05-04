"""H3 density enrichment — urban/suburban/rural context for each POI.

Counts POIs per H3 resolution-7 cell (~5 km² area) and classifies the
surrounding area. Zero network calls, runs in seconds on any dataset size.

Output columns:
  h3_r7         — H3 index at resolution 7 (parent cell)
  poi_density   — POIs per km² in that cell
  area_type     — 'urban' | 'suburban' | 'rural' | 'remote'
  cell_poi_count — raw count of POIs in the H3 r7 cell
"""

from __future__ import annotations

import logging
from pathlib import Path

import h3
import pandas as pd

from pipeline.enrich.base import EnrichmentBase

log = logging.getLogger(__name__)

H3_RES         = 7          # ~5.16 km² cell area
H3_CELL_AREA   = 5.16       # km² at resolution 7 (approximate average)

# Thresholds (POIs per km²)
URBAN_THR      = 400
SUBURBAN_THR   = 50
RURAL_THR      = 5


def _classify(density: float) -> str:
    if density >= URBAN_THR:    return "urban"
    if density >= SUBURBAN_THR: return "suburban"
    if density >= RURAL_THR:    return "rural"
    return "remote"


class DensityEnrichment(EnrichmentBase):
    NAME        = "density"
    DESCRIPTION = "H3 resolution-7 POI density and urban/suburban/rural area classification. Zero network calls."
    COLUMNS     = ["h3_r7", "cell_poi_count", "poi_density", "area_type"]

    def enrich(self, core_df: pd.DataFrame, enrich_dir: Path) -> pd.DataFrame:
        df = core_df[["id", "lat", "lon"]].dropna(subset=["lat", "lon"]).copy()
        log.info(f"  Computing H3 r{H3_RES} density for {len(df):,} POIs…")

        df["h3_r7"] = df.apply(
            lambda r: h3.latlng_to_cell(r["lat"], r["lon"], H3_RES), axis=1
        )

        # Count POIs per cell
        cell_counts = df["h3_r7"].value_counts().rename("cell_poi_count").reset_index()
        cell_counts.columns = ["h3_r7", "cell_poi_count"]
        cell_counts["poi_density"] = (cell_counts["cell_poi_count"] / H3_CELL_AREA).round(1)
        cell_counts["area_type"]   = cell_counts["poi_density"].apply(_classify)

        result = df[["id", "h3_r7"]].merge(cell_counts, on="h3_r7", how="left")

        counts = result["area_type"].value_counts().to_dict()
        log.info(f"  Area classification: {counts}")
        return result[["id"] + self.COLUMNS]
