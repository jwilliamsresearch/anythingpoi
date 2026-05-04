"""Abstract base class for all Beacon enrichments."""

from __future__ import annotations

import json
import logging
import time
from abc import ABC, abstractmethod
from pathlib import Path

import geopandas as gpd
import pandas as pd

log = logging.getLogger(__name__)


class EnrichmentBase(ABC):
    # Subclasses must define these
    NAME: str        # e.g. "wikidata"
    DESCRIPTION: str # human-readable, shown in manifest
    COLUMNS: list[str]  # columns produced (not including 'id')
    PROJECT: str = "beacon"  # namespace in manifest

    # ------------------------------------------------------------------ #
    # Abstract interface
    # ------------------------------------------------------------------ #

    @abstractmethod
    def enrich(self, core_df: pd.DataFrame, enrich_dir: Path) -> pd.DataFrame:
        """Produce the enrichment table.

        Args:
            core_df:    Full Aurora core dataset (read-only — do not modify).
            enrich_dir: output/<region>/enrichments/ — may read sibling files.

        Returns:
            DataFrame with columns ['id'] + COLUMNS. May be a subset of
            core_df rows (only those for which data is available).
        """
        ...

    # ------------------------------------------------------------------ #
    # Runner (called by CLI / enrich_run.py)
    # ------------------------------------------------------------------ #

    def run(self, region_dir: Path, force: bool = False) -> Path:
        """Load Aurora core, call enrich(), save parquet, update manifest.

        Args:
            region_dir: e.g. Path("output/canada")
            force:      Re-run even if parquet already exists.

        Returns:
            Path to the written parquet file.
        """
        enrich_dir = region_dir / "enrichments"
        enrich_dir.mkdir(parents=True, exist_ok=True)
        out_path = enrich_dir / f"{self.NAME}.parquet"

        if out_path.exists() and not force:
            log.info(f"[{self.NAME}] Already exists — skipping (use --force to re-run).")
            return out_path

        log.info(f"[{self.NAME}] Loading Aurora core from {region_dir / 'geoparquet'}…")
        core_df = _load_core(region_dir / "geoparquet")
        log.info(f"[{self.NAME}] {len(core_df):,} core POIs loaded.")

        t0 = time.perf_counter()
        result = self.enrich(core_df, enrich_dir)
        elapsed = time.perf_counter() - t0

        # Validate output
        if "id" not in result.columns:
            raise ValueError(f"[{self.NAME}] enrich() must return a DataFrame with an 'id' column.")
        missing = [c for c in self.COLUMNS if c not in result.columns]
        if missing:
            raise ValueError(f"[{self.NAME}] enrich() missing declared columns: {missing}")

        # Save
        result[["id"] + self.COLUMNS].to_parquet(out_path, index=False, compression="zstd")
        coverage = len(result) / len(core_df) * 100 if len(core_df) else 0
        log.info(
            f"[{self.NAME}] Saved {len(result):,} rows ({coverage:.1f}% coverage) "
            f"→ {out_path}  [{elapsed:.1f}s]"
        )

        _update_manifest(enrich_dir, self, result, coverage)
        return out_path


# ------------------------------------------------------------------ #
# Shared helpers
# ------------------------------------------------------------------ #

def _load_core(geoparquet_dir: Path) -> pd.DataFrame:
    """Load all tier parquet files from the Aurora geoparquet directory."""
    files = list(geoparquet_dir.glob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"No parquet files in {geoparquet_dir}")
    from shapely import wkb as shapely_wkb
    import h3 as _h3
    frames = []
    for f in files:
        df_f = pd.read_parquet(f)
        if "geometry" in df_f.columns:
            geoms = df_f["geometry"].apply(
                lambda g: shapely_wkb.loads(g) if (g is not None and g == g) else None
            )
            df_f["lon"] = geoms.apply(lambda g: g.x if g else None)
            df_f["lat"] = geoms.apply(lambda g: g.y if g else None)
            df_f = df_f.drop(columns="geometry")
        frames.append(df_f)
    df = pd.concat(frames, ignore_index=True)
    if "h3_index" not in df.columns:
        df["h3_index"] = df.apply(
            lambda r: _h3.latlng_to_cell(r["lat"], r["lon"], 11)
            if (r.get("lat") and r.get("lon")) else None,
            axis=1,
        )
    return df


def _update_manifest(enrich_dir: Path, enrichment: "EnrichmentBase",
                     result: pd.DataFrame, coverage: float) -> None:
    manifest_path = enrich_dir / "manifest.json"
    manifest: dict = {}
    if manifest_path.exists():
        with open(manifest_path) as f:
            manifest = json.load(f)

    manifest.setdefault("enrichments", {})[enrichment.NAME] = {
        "file":         f"{enrichment.NAME}.parquet",
        "description":  enrichment.DESCRIPTION,
        "project":      enrichment.PROJECT,
        "columns":      enrichment.COLUMNS,
        "row_count":    len(result),
        "coverage_pct": round(coverage, 2),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)
