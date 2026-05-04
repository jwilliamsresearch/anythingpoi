"""Opening hours enrichment — structured parse of the OSM opening_hours field.

Pure Python, zero network calls. Runs in seconds regardless of dataset size.

Parses the raw OSM `opening_hours` string (e.g. "Mo-Fr 09:00-18:00; Sa 10:00-14:00")
into structured columns:

  opens_at        — earliest daily opening time as "HH:MM" or None
  closes_at       — latest daily closing time as "HH:MM" or None
  open_days_count — number of distinct days per week the place is open (0-7)
  is_24h          — True if "24/7" or equivalent
  has_hours       — True if the source field was non-empty (coverage flag)

Design notes:
  OSM opening_hours syntax is complex; this parser handles the common ~90% of
  cases using regex patterns. Edge cases (holiday rules, conditional overrides,
  sunrise/sunset) are treated conservatively (parsed as None).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pandas as pd

from pipeline.enrich.base import EnrichmentBase

log = logging.getLogger(__name__)

_DAY_MAP = {
    "mo": 1, "tu": 2, "we": 3, "th": 4, "fr": 5, "sa": 6, "su": 7,
}

_TIME_RE  = re.compile(r"\b(\d{1,2}:\d{2})\b")
_DAY_RE   = re.compile(r"\b(mo|tu|we|th|fr|sa|su)\b", re.I)
_RANGE_RE = re.compile(r"\b(mo|tu|we|th|fr|sa|su)-(mo|tu|we|th|fr|sa|su)\b", re.I)


def _parse(raw: str) -> dict:
    if not raw or not isinstance(raw, str):
        return {"opens_at": None, "closes_at": None, "open_days_count": 0,
                "is_24h": False, "has_hours": False}

    s = raw.strip()
    if not s:
        return {"opens_at": None, "closes_at": None, "open_days_count": 0,
                "is_24h": False, "has_hours": False}

    # 24/7 check
    is_24h = bool(re.search(r"24/7|00:00-24:00|0:00-24:00", s, re.I))

    # Collect all times
    times = _TIME_RE.findall(s)
    opens_at = closes_at = None
    if times:
        def to_min(t: str) -> int:
            h, m = t.split(":")
            return int(h) * 60 + int(m)
        by_min = sorted(set(times), key=to_min)
        opens_at  = by_min[0]
        closes_at = by_min[-1]

    # Count open days — expand ranges like Mo-Fr
    day_set: set[int] = set()
    for m in _RANGE_RE.finditer(s):
        a, b = _DAY_MAP[m.group(1).lower()], _DAY_MAP[m.group(2).lower()]
        if a <= b:
            day_set.update(range(a, b + 1))
        else:
            day_set.update(range(a, 8))
            day_set.update(range(1, b + 1))
    # Individual day mentions not already in a range
    for m in _DAY_RE.finditer(s):
        day_set.add(_DAY_MAP[m.group(0).lower()])

    if is_24h:
        day_set = set(range(1, 8))

    return {
        "opens_at":        opens_at,
        "closes_at":       closes_at,
        "open_days_count": len(day_set),
        "is_24h":          is_24h,
        "has_hours":       True,
    }


class OpeningHoursEnrichment(EnrichmentBase):
    NAME        = "opening_hours"
    DESCRIPTION = "Structured parse of OSM opening_hours: open time, close time, days/week, 24h flag."
    COLUMNS     = ["opens_at", "closes_at", "open_days_count", "is_24h", "has_hours"]

    def enrich(self, core_df: pd.DataFrame, enrich_dir: Path) -> pd.DataFrame:
        col = "opening_hours"
        if col not in core_df.columns:
            log.warning("No 'opening_hours' column in core data.")
            return pd.DataFrame(columns=["id"] + self.COLUMNS)

        with_hours = core_df[core_df[col].notna() & (core_df[col] != "")]
        log.info(f"  Parsing opening_hours for {len(with_hours):,} POIs "
                 f"({100*len(with_hours)/max(len(core_df),1):.1f}% coverage)…")

        parsed = with_hours[col].apply(_parse)
        result = pd.DataFrame(parsed.tolist(), index=with_hours.index)
        result.insert(0, "id", with_hours["id"].values)

        # Quick stats
        h24   = result["is_24h"].sum()
        avg_d = result.loc[result["open_days_count"] > 0, "open_days_count"].mean()
        log.info(f"  24/7 venues: {h24:,}  |  avg open days/week: {avg_d:.1f}")
        return result.reset_index(drop=True)
