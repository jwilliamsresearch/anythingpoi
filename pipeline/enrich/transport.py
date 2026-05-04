"""Transport enrichment — nearest transport stop for each POI.

Derived entirely from the Aurora core dataset itself (no external API).
Transport stops are already in the Infrastructure / Transportation tier
parquet files as OSM nodes with railway=station, highway=bus_stop, etc.

Uses a two-step spatial search:
  1. H3 k-ring pre-filter to get candidate stops quickly.
  2. Haversine distance to pick the single nearest stop.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path

import h3
import pandas as pd

from pipeline.enrich.base import EnrichmentBase

log = logging.getLogger(__name__)

# OSM tier2 values that represent transport stops
TRANSPORT_TIER2 = {
    "Train Station", "Underground Station", "Bus Stop", "Ferry Terminal",
    "Tram Stop", "Light Rail Station", "Airport", "Cable Car",
}

H3_RING  = 5   # ~500m radius at res 11; widen if no stop found
H3_MAX   = 10  # max ring before giving up
EARTH_R  = 6_371_000.0  # metres


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = math.radians
    dlat = r(lat2 - lat1)
    dlon = r(lon2 - lon1)
    a = math.sin(dlat/2)**2 + math.cos(r(lat1)) * math.cos(r(lat2)) * math.sin(dlon/2)**2
    return EARTH_R * 2 * math.asin(math.sqrt(a))


class TransportEnrichment(EnrichmentBase):
    NAME        = "transport"
    DESCRIPTION = "Nearest transport stop (name, type, distance) derived from Aurora OSM data."
    COLUMNS     = ["stop_name", "stop_type", "stop_id", "distance_m"]

    def enrich(self, core_df: pd.DataFrame, enrich_dir: Path) -> pd.DataFrame:
        # Identify transport stops within the core data
        stops = core_df[core_df["tier2"].isin(TRANSPORT_TIER2)].copy()
        if stops.empty:
            log.warning("No transport stops found in core data — check tier2 values.")
            return pd.DataFrame(columns=["id"] + self.COLUMNS)

        log.info(f"  {len(stops):,} transport stops found in core data.")

        # Build H3 index for stops: cell → list of stop rows
        h3_stop_idx: dict[str, list[dict]] = {}
        for row in stops[["id", "name", "tier2", "h3_index", "lat", "lon"]].itertuples(index=False):
            cell = row.h3_index
            if cell:
                h3_stop_idx.setdefault(cell, []).append({
                    "id": row.id, "name": row.name, "tier2": row.tier2,
                    "lat": row.lat, "lon": row.lon,
                })

        # Non-stop POIs get enriched
        pois = core_df[~core_df["tier2"].isin(TRANSPORT_TIER2)]
        log.info(f"  Finding nearest stop for {len(pois):,} non-transport POIs…")

        rows = []
        report_every = max(1, len(pois) // 20)
        for i, poi in enumerate(pois[["id", "lat", "lon", "h3_index"]].itertuples(index=False)):
            if i % report_every == 0 and i > 0:
                log.info(f"  … {i:,}/{len(pois):,}")

            cell = poi.h3_index
            if not cell or not poi.lat or not poi.lon:
                continue

            # Expand ring until a stop is found
            candidates: list[dict] = []
            for ring in range(1, H3_MAX + 1):
                for nbr in h3.grid_disk(cell, ring):
                    candidates.extend(h3_stop_idx.get(nbr, []))
                if candidates:
                    break

            if not candidates:
                continue

            # Pick nearest by haversine
            best = min(
                candidates,
                key=lambda s: _haversine(poi.lat, poi.lon, s["lat"], s["lon"]),
            )
            rows.append({
                "id":         poi.id,
                "stop_name":  best["name"],
                "stop_type":  best["tier2"],
                "stop_id":    best["id"],
                "distance_m": round(_haversine(poi.lat, poi.lon, best["lat"], best["lon"])),
            })

        log.info(f"  {len(rows):,} POIs matched to a transport stop.")
        return pd.DataFrame(rows, columns=["id"] + self.COLUMNS)
