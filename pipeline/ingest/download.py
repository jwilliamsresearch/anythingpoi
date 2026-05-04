"""Auto-download Geofabrik OSM PBF sub-region extracts.

Files are downloaded in parallel (threads, I/O-bound) and cached locally so
re-runs skip the download entirely.  A .part suffix is used during download so
interrupted files are never mistaken for complete ones.
"""

import logging
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

log = logging.getLogger(__name__)

GEOFABRIK_BASE = "https://download.geofabrik.de"

# Region preset → list of Geofabrik sub-paths (relative to GEOFABRIK_BASE)
REGION_PBFS: dict[str, list[str]] = {
    "toronto": [
        "north-america/canada/ontario-latest.osm.pbf",
    ],
    "ontario": [
        "north-america/canada/ontario-latest.osm.pbf",
    ],
    "canada": [
        "north-america/canada/alberta-latest.osm.pbf",
        "north-america/canada/british-columbia-latest.osm.pbf",
        "north-america/canada/manitoba-latest.osm.pbf",
        "north-america/canada/new-brunswick-latest.osm.pbf",
        "north-america/canada/newfoundland-and-labrador-latest.osm.pbf",
        "north-america/canada/northwest-territories-latest.osm.pbf",
        "north-america/canada/nova-scotia-latest.osm.pbf",
        "north-america/canada/nunavut-latest.osm.pbf",
        "north-america/canada/ontario-latest.osm.pbf",
        "north-america/canada/prince-edward-island-latest.osm.pbf",
        "north-america/canada/quebec-latest.osm.pbf",
        "north-america/canada/saskatchewan-latest.osm.pbf",
        "north-america/canada/yukon-latest.osm.pbf",
    ],
    "uk": [
        "europe/great-britain/england-latest.osm.pbf",
        "europe/great-britain/scotland-latest.osm.pbf",
        "europe/great-britain/wales-latest.osm.pbf",
    ],
    "turkey": [
        "europe/turkey-latest.osm.pbf",
    ],
    "australia": [
        "australia-oceania/australia-latest.osm.pbf",
    ],
    "germany": [
        "europe/germany-latest.osm.pbf",
    ],
    "netherlands": [
        "europe/netherlands-latest.osm.pbf",
    ],
}


def _download_one(url: str, dest_path: str) -> str:
    """Download *url* to *dest_path*, logging progress every 10%. Returns dest_path."""
    filename = os.path.basename(dest_path)
    part_path = dest_path + ".part"
    last_logged = [-1]

    def _hook(block_num: int, block_size: int, total_size: int) -> None:
        if total_size > 0:
            pct = min(100, block_num * block_size * 100 // total_size)
            if pct // 10 != last_logged[0] // 10:
                last_logged[0] = pct
                log.info(f"    {filename}: {pct}%")

    log.info(f"  Downloading: {url}")
    urllib.request.urlretrieve(url, part_path, reporthook=_hook)
    os.replace(part_path, dest_path)
    size_mb = os.path.getsize(dest_path) / 1024 / 1024
    log.info(f"  Done: {filename} ({size_mb:.0f} MB)")
    return dest_path


def ensure_region_pbfs(region: str, pbf_dir: str) -> list[str]:
    """Return local paths for all PBFs in *region*, downloading any that are missing.

    Up to 4 files download in parallel (thread pool — I/O bound).
    Already-cached files are skipped instantly.
    """
    if region not in REGION_PBFS:
        raise ValueError(
            f"No Geofabrik sub-regions defined for '{region}'. "
            f"Known regions: {list(REGION_PBFS)}"
        )

    os.makedirs(pbf_dir, exist_ok=True)
    to_download: list[tuple[str, str]] = []
    local_paths: list[str] = []

    for sub in REGION_PBFS[region]:
        filename = sub.split("/")[-1]
        local = os.path.join(pbf_dir, filename)
        local_paths.append(local)
        if os.path.isfile(local):
            size_mb = os.path.getsize(local) / 1024 / 1024
            log.info(f"  Cached: {filename} ({size_mb:.0f} MB)")
        else:
            to_download.append((f"{GEOFABRIK_BASE}/{sub}", local))

    if to_download:
        log.info(f"  Fetching {len(to_download)} PBF(s) in parallel …")
        with ThreadPoolExecutor(max_workers=min(len(to_download), 4)) as pool:
            futures = {
                pool.submit(_download_one, url, dest): dest
                for url, dest in to_download
            }
            for fut in as_completed(futures):
                try:
                    fut.result()
                except Exception as exc:
                    log.error(f"  Download failed: {exc}")

    return local_paths
