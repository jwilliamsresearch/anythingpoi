"""EnrichmentStore — join Aurora core with any Beacon enrichment tables.

The core data is NEVER modified. All joins are done in-memory on demand.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

from pipeline.enrich.base import _load_core
from pipeline.enrich.manifest import Manifest

log = logging.getLogger(__name__)


class EnrichmentStore:
    """Read-only view over a region's Aurora core + Beacon enrichments.

    Args:
        region_dir: e.g. Path("output/canada")
    """

    def __init__(self, region_dir: str | Path) -> None:
        self._region_dir  = Path(region_dir)
        self._enrich_dir  = self._region_dir / "enrichments"
        self._geoparquet  = self._region_dir / "geoparquet"
        self._manifest    = Manifest(self._enrich_dir)
        self._core_cache: pd.DataFrame | None = None

    # ------------------------------------------------------------------ #
    # Discovery
    # ------------------------------------------------------------------ #

    def available(self) -> list[str]:
        """List enrichment names present in the manifest."""
        return self._manifest.available()

    def info(self, name: str) -> dict:
        return self._manifest.info(name)

    def summary(self) -> str:
        return self._manifest.summary()

    # ------------------------------------------------------------------ #
    # Core loader (cached)
    # ------------------------------------------------------------------ #

    def core(self) -> pd.DataFrame:
        """Load the Aurora core dataset (cached after first call)."""
        if self._core_cache is None:
            self._core_cache = _load_core(self._geoparquet)
        return self._core_cache

    # ------------------------------------------------------------------ #
    # Join
    # ------------------------------------------------------------------ #

    def join(
        self,
        enrichments: list[str] | None = None,
        how: str = "left",
    ) -> pd.DataFrame:
        """Return Aurora core joined with the requested enrichment tables.

        Args:
            enrichments: List of enrichment names (e.g. ["wikidata", "llm_descriptions"]).
                         None means all available enrichments.
            how:         pandas merge how ("left" keeps all core rows).

        Returns:
            DataFrame. Core columns first, then enrichment columns.
            Core data is never modified — this is a fresh joined copy.
        """
        df = self.core().copy()

        names = enrichments if enrichments is not None else self.available()
        for name in names:
            path = self._manifest.parquet_path(name, self._enrich_dir)
            if path is None:
                log.warning(f"Enrichment '{name}' not found — skipping.")
                continue
            enrich_df = pd.read_parquet(path)
            # Drop columns that already exist (except 'id') to avoid _x/_y suffixes
            overlap = [c for c in enrich_df.columns if c in df.columns and c != "id"]
            if overlap:
                enrich_df = enrich_df.drop(columns=overlap)
            df = df.merge(enrich_df, on="id", how=how)
            log.debug(f"Joined '{name}': {len(enrich_df):,} rows.")

        return df

    # ------------------------------------------------------------------ #
    # Single POI lookup
    # ------------------------------------------------------------------ #

    def get(self, poi_id: str, enrichments: list[str] | None = None) -> dict | None:
        """Return a single POI dict with all requested enrichments merged in.

        Returns None if the id is not found in the core dataset.
        """
        df = self.join(enrichments=enrichments, how="left")
        rows = df[df["id"] == poi_id]
        if rows.empty:
            return None
        return rows.iloc[0].to_dict()

    # ------------------------------------------------------------------ #
    # Load a single enrichment table directly
    # ------------------------------------------------------------------ #

    def load(self, name: str) -> pd.DataFrame | None:
        """Load a single enrichment parquet without joining to core."""
        path = self._manifest.parquet_path(name, self._enrich_dir)
        if path is None:
            log.warning(f"Enrichment '{name}' not found.")
            return None
        return pd.read_parquet(path)
