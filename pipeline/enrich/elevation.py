"""Elevation enrichment — metres above sea level for each POI.

Downloads SRTM1 HGT tiles from AWS S3 (elevation-tiles-prod/skadi) — public,
no auth, reliable. Each 1°×1° tile is ~2 MB gzipped and cached locally.
After the first region run the cache is warm and re-runs complete in seconds.

Cache: output/{region}/enrichments/.hgt_cache/
Resolution: SRTM1 (~30m / 1 arc-second).
"""

from __future__ import annotations

import gzip
import logging
import math
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

from pipeline.enrich.base import EnrichmentBase

log = logging.getLogger(__name__)

AWS_SKADI = "https://s3.amazonaws.com/elevation-tiles-prod/skadi"
TIMEOUT   = 30
NO_DATA   = -32768


# ── HGT tile helpers ──────────────────────────────────────────────────────────

def _tile_name(lat_floor: int, lon_floor: int) -> str:
    ns = "N" if lat_floor >= 0 else "S"
    ew = "E" if lon_floor >= 0 else "W"
    return f"{ns}{abs(lat_floor):02d}{ew}{abs(lon_floor):03d}"


def _download_tile(name: str, cache_dir: Path) -> Path | None:
    """Download tile from AWS skadi into cache_dir. Returns path or None on failure."""
    cache_path = cache_dir / f"{name}.hgt"
    if cache_path.exists():
        return cache_path

    # AWS skadi directory structure: /skadi/{NS}{lat}/{name}.hgt.gz
    lat_part = name[:3]   # e.g. "N43"
    url = f"{AWS_SKADI}/{lat_part}/{name}.hgt.gz"
    log.info(f"  Downloading {name} from AWS S3…  ({url})")
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "AnythingPOI-Beacon/0.3"}
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            gz_data = resp.read()
        raw = gzip.decompress(gz_data)
        cache_path.write_bytes(raw)
        log.info(f"  Cached {name}.hgt  ({len(raw)//1024:,} KB)")
        return cache_path
    except Exception as exc:
        log.warning(f"  Could not download {name}: {exc}")
        return None


def _load_tile(path: Path) -> np.ndarray | None:
    """Load HGT file into int16 array (N×N, N=3601 for SRTM1)."""
    raw = path.read_bytes()
    n = int(math.sqrt(len(raw) // 2))   # 3601 for SRTM1, 1201 for SRTM3
    if n * n * 2 != len(raw):
        log.warning(f"  Unexpected HGT size {len(raw)} for {path.name} — skipping")
        return None
    return np.frombuffer(raw, dtype=">i2").reshape(n, n)


def _elevation_from_array(arr: np.ndarray, lat: float, lon: float) -> float | None:
    """Bilinear-nearest elevation lookup within a loaded HGT tile."""
    n      = arr.shape[0]
    lat_fl = math.floor(lat)
    lon_fl = math.floor(lon)
    # Row 0 = north edge (lat_fl+1), row n-1 = south edge (lat_fl)
    row = int(round((lat_fl + 1 - lat) * (n - 1)))
    col = int(round((lon - lon_fl) * (n - 1)))
    row = max(0, min(n - 1, row))
    col = max(0, min(n - 1, col))
    val = int(arr[row, col])
    return None if val == NO_DATA else float(val)


# ── Enrichment class ──────────────────────────────────────────────────────────

class ElevationEnrichment(EnrichmentBase):
    NAME        = "elevation"
    DESCRIPTION = "Elevation (m ASL) from SRTM1 tiles via AWS S3. Cached locally after first run."
    COLUMNS     = ["elevation_m"]

    def __init__(self, sample: int | None = None) -> None:
        self._sample = sample

    def enrich(self, core_df: pd.DataFrame, enrich_dir: Path) -> pd.DataFrame:
        df = core_df[["id", "lat", "lon"]].dropna(subset=["lat", "lon"]).copy()
        if self._sample:
            df = df.head(self._sample)

        total     = len(df)
        cache_dir = enrich_dir / ".hgt_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        log.info(f"  Fetching elevation for {total:,} POIs  (cache: {cache_dir})")

        # ── Identify and download needed tiles ────────────────────────────────
        unique_tiles = {
            (math.floor(r.lat), math.floor(r.lon))
            for r in df.itertuples(index=False)
        }
        log.info(f"  {len(unique_tiles)} tile(s) needed: "
                 f"{', '.join(_tile_name(la, lo) for la, lo in sorted(unique_tiles))}")

        tile_arrays: dict[tuple[int, int], np.ndarray | None] = {}
        for lat_fl, lon_fl in sorted(unique_tiles):
            name = _tile_name(lat_fl, lon_fl)
            path = _download_tile(name, cache_dir)
            tile_arrays[(lat_fl, lon_fl)] = _load_tile(path) if path else None

        # ── Lookup elevation for every POI ────────────────────────────────────
        results: dict[str, float] = {}
        for row in df.itertuples(index=False):
            key = (math.floor(row.lat), math.floor(row.lon))
            arr = tile_arrays.get(key)
            if arr is not None:
                elev = _elevation_from_array(arr, row.lat, row.lon)
                if elev is not None:
                    results[row.id] = round(elev, 1)

        log.info(f"  {len(results):,}/{total:,} elevation values obtained.")
        if results:
            return pd.DataFrame(
                [{"id": k, "elevation_m": v} for k, v in results.items()]
            )
        return pd.DataFrame(columns=["id"] + self.COLUMNS)
