"""Wikidata enrichment — fetch English labels + descriptions for POIs with a QID.

Uses the Wikidata Action API in batches of 50. No auth required.
Only POIs where the `wikidata` column is populated are processed (~5-10% of dataset).
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

from pipeline.enrich.base import EnrichmentBase

log = logging.getLogger(__name__)

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
BATCH_SIZE   = 25          # smaller batches = fewer 429s
RATE_DELAY   = 1.0         # base delay between requests
MAX_RETRIES  = 6           # exponential backoff up to ~64s


def _fetch_batch(qids: list[str]) -> dict[str, dict]:
    """Fetch labels + descriptions for a batch of QIDs. Returns {qid: {label, description}}."""
    params = urllib.parse.urlencode({
        "action":    "wbgetentities",
        "ids":       "|".join(qids),
        "props":     "labels|descriptions",
        "languages": "en",
        "format":    "json",
    })
    url = f"{WIKIDATA_API}?{params}"
    req = urllib.request.Request(
        url, headers={"User-Agent": "AnythingPOI-Beacon/0.2 (anythingpoi.com; mailto:contact@anythingpoi.com)"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read())

    results: dict[str, dict] = {}
    for qid, entity in data.get("entities", {}).items():
        label = entity.get("labels", {}).get("en", {}).get("value")
        desc  = entity.get("descriptions", {}).get("en", {}).get("value")
        if label or desc:
            results[qid] = {"wd_label": label, "wd_description": desc}
    return results


def _fetch_batch_with_backoff(qids: list[str], batch_num: int) -> dict[str, dict] | None:
    """Fetch a batch with exponential backoff on 429/5xx. Returns None on permanent failure."""
    import random
    delay = RATE_DELAY
    for attempt in range(MAX_RETRIES):
        try:
            return _fetch_batch(qids)
        except Exception as exc:
            msg = str(exc)
            is_rate = "429" in msg or "503" in msg or "Too Many" in msg
            if not is_rate or attempt == MAX_RETRIES - 1:
                log.warning(f"  Batch {batch_num} failed after {attempt+1} attempts: {exc}")
                return None
            jitter = random.uniform(0, delay * 0.3)
            log.debug(f"  Batch {batch_num} rate-limited, retry {attempt+1} in {delay:.1f}s")
            time.sleep(delay + jitter)
            delay = min(delay * 2, 64)
    return None


class WikidataEnrichment(EnrichmentBase):
    NAME        = "wikidata"
    DESCRIPTION = "English label and description from Wikidata, matched via QID in Aurora core."
    COLUMNS     = ["wd_label", "wd_description"]

    def enrich(self, core_df: pd.DataFrame, enrich_dir: Path) -> pd.DataFrame:
        if "wikidata" not in core_df.columns:
            log.warning("Core data has no 'wikidata' column — returning empty enrichment.")
            return pd.DataFrame(columns=["id"] + self.COLUMNS)

        # Only rows that have a Wikidata QID
        has_qid = core_df[core_df["wikidata"].notna() & (core_df["wikidata"] != "")]
        if has_qid.empty:
            log.info("No Wikidata QIDs found in core data.")
            return pd.DataFrame(columns=["id"] + self.COLUMNS)

        qid_to_id = dict(zip(has_qid["wikidata"], has_qid["id"]))
        all_qids  = list(qid_to_id.keys())
        log.info(f"  Fetching {len(all_qids):,} Wikidata QIDs in batches of {BATCH_SIZE}…")

        fetched: dict[str, dict] = {}
        for i in range(0, len(all_qids), BATCH_SIZE):
            batch      = all_qids[i : i + BATCH_SIZE]
            batch_num  = i // BATCH_SIZE
            result     = _fetch_batch_with_backoff(batch, batch_num)
            if result:
                fetched.update(result)
            time.sleep(RATE_DELAY)
            if i % (BATCH_SIZE * 40) == 0 and i > 0:
                log.info(f"  … {i:,}/{len(all_qids):,} QIDs fetched ({len(fetched):,} matched)")

        rows = []
        for qid, data in fetched.items():
            poi_id = qid_to_id.get(qid)
            if poi_id:
                rows.append({"id": poi_id, **data})

        log.info(f"  {len(rows):,} Wikidata records returned.")
        return pd.DataFrame(rows, columns=["id"] + self.COLUMNS)
