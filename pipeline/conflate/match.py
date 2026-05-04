"""Conflate OSM and Overture POI DataFrames.

Algorithm (per spec):
  1. Build a lookup: h3_index → list of Overture rows.
  2. For each OSM row, query that hex + k=1 ring of neighbours.
  3. Accept a pair if:
       distance  < 50 m
       tier2     matches exactly
       jaro_winkler(name_a, name_b) > 0.85
  4. When a match is found, merge the two rows (OSM wins for coordinates;
     union of attribute fields; sources = ['osm', 'overture']).
  5. Unmatched rows are kept as single-source POIs.
"""

import logging
import uuid
from math import radians, sin, cos, asin, sqrt

import h3
import pandas as pd
from jellyfish import jaro_winkler_similarity

# Deterministic UUID namespace for AnythingPOI — derived from the project DNS name so
# the same source ID always produces the same at_* UUID across pipeline re-runs.
_ANYTHINGPOI_NS = uuid.uuid5(uuid.NAMESPACE_DNS, "atpoi.io")


def _make_id(source_id: str) -> str:
    """Return a stable 'at_<hex>' ID derived from the given source ID."""
    return "at_" + uuid.uuid5(_ANYTHINGPOI_NS, source_id).hex

log = logging.getLogger(__name__)

_DIST_THRESHOLD  = 50.0   # metres
_NAME_THRESHOLD  = 0.85
_EARTH_RADIUS_M  = 6_371_000


def _haversine(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    phi1, phi2 = radians(lat1), radians(lat2)
    dphi       = radians(lat2 - lat1)
    dlambda    = radians(lon2 - lon1)
    a = sin(dphi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(dlambda / 2) ** 2
    return 2 * _EARTH_RADIUS_M * asin(sqrt(max(0.0, min(1.0, a))))


def _best_attr(*values):
    """Return first non-None, non-empty value."""
    for v in values:
        if v and str(v).strip():
            return str(v).strip()
    return None


def _conflate_worker(args):
    """Worker function to conflate a chunk of OSM records."""
    osm_chunk, ov_lookup = args
    results = []

    for osm_row in osm_chunk:
        hex_idx = osm_row["h3_index"]
        # k-ring of radius 1 = same hex + 6 immediate neighbours
        search_hexes = h3.grid_disk(hex_idx, 1)

        best_match = None
        best_dist = _DIST_THRESHOLD + 1
        best_score = 0
        
        # Consensus signals - must be initialized for cases with no match
        web_match = phone_match = st_match = house_match = pc_match = wiki_match = cuisine_match = False

        for h in search_hexes:
            for ov_row in ov_lookup.get(h, []):
                # Category gate
                if osm_row["tier2"] != ov_row["tier2"]:
                    continue
                # Distance gate
                dist = _haversine(
                    osm_row["lon"], osm_row["lat"],
                    ov_row["lon"],  ov_row["lat"],
                )
                if dist >= _DIST_THRESHOLD:
                    continue
                # Name similarity gate
                name_score = jaro_winkler_similarity(
                    osm_row["name"].lower(), ov_row["name"].lower()
                )
                if name_score < _NAME_THRESHOLD:
                    continue
                
                # We want the closest match with a good name score
                if dist < best_dist:
                    best_dist = dist
                    best_match = ov_row
                    best_score = name_score
                    # Consensus flags
                    osm_web = str(osm_row.get("website") or "").lower().strip("/")
                    ov_web = str(ov_row.get("website") or "").lower().strip("/")
                    web_match = (osm_web == ov_web) if osm_web and ov_web else False
                    
                    osm_phone = "".join(filter(str.isdigit, str(osm_row.get("phone") or "")))
                    ov_phone = "".join(filter(str.isdigit, str(ov_row.get("phone") or "")))
                    phone_match = (osm_phone == ov_phone) if osm_phone and ov_phone else False
                    
                    # Address Consensus
                    osm_st = str(osm_row.get("addr_street") or "").lower().strip()
                    ov_st = str(ov_row.get("addr_street") or "").lower().strip()
                    st_match = (osm_st == ov_st) if osm_st and ov_st else False
                    
                    osm_house = str(osm_row.get("addr_house") or "").lower().strip()
                    ov_house = str(ov_row.get("addr_house") or "").lower().strip()
                    house_match = (osm_house == ov_house) if osm_house and ov_house else False
                    
                    osm_pc = str(osm_row.get("addr_postcode") or "").lower().replace(" ", "")
                    ov_pc = str(ov_row.get("addr_postcode") or "").lower().replace(" ", "")
                    pc_match = (osm_pc == ov_pc) if osm_pc and ov_pc else False
                    
                    # Identity Consensus
                    osm_wiki = str(osm_row.get("wikidata") or "")
                    ov_wiki = str(ov_row.get("wikidata") or "")
                    wiki_match = (osm_wiki == ov_wiki) if osm_wiki and ov_wiki else False
                    
                    osm_cuisine = str(osm_row.get("cuisine") or "").lower().split(";")[0]
                    ov_cuisine = str(ov_row.get("cuisine") or "").lower()
                    cuisine_match = (osm_cuisine == ov_cuisine) if osm_cuisine and ov_cuisine else False

        results.append((osm_row, best_match, best_dist, best_score, web_match, phone_match, st_match, house_match, pc_match, wiki_match, cuisine_match))
    return results


def conflate(osm_df: pd.DataFrame, overture_df: pd.DataFrame) -> pd.DataFrame:
    """Return merged DataFrame with 'sources' list column and best attributes."""
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    log.info(f"  Building Overture lookup table for {len(overture_df):,} records...")
    ov_lookup: dict[str, list[dict]] = {}
    ov_records = overture_df.to_dict("records")
    for row in ov_records:
        ov_lookup.setdefault(row["h3_index"], []).append(row)

    osm_records = osm_df.to_dict("records")
    chunk_size = 50000
    chunks = [osm_records[i : i + chunk_size] for i in range(0, len(osm_records), chunk_size)]

    log.info(f"  Conflating {len(osm_records):,} OSM records using {multiprocessing.cpu_count()} cores...")
    
    all_worker_results = []
    with ProcessPoolExecutor() as executor:
        futures = [executor.submit(_conflate_worker, (chunk, ov_lookup)) for chunk in chunks]
        for future in futures:
            all_worker_results.append(future.result())

    # Resolve matches and prevent double-matching Overture POIs
    merged_rows: list[dict] = []
    matched_overture_ids: set[str] = set()
    
    # We'll first process matches. If two OSM points matched the same Overture point,
    # the first one encountered wins (standard behavior).
    for chunk_res in all_worker_results:
        for (osm_row, best_match, match_dist, match_score, web_match, phone_match, 
             st_match, house_match, pc_match, wiki_match, cuisine_match) in chunk_res:
            if best_match is not None and best_match["overture_id"] not in matched_overture_ids:
                matched_overture_ids.add(best_match["overture_id"])
                merged_rows.append({
                    "id":                   _make_id(osm_row["osm_id"]),
                    "osm_id":               osm_row["osm_id"],
                    "overture_id":          best_match["overture_id"],
                    "name":                 osm_row["name"],
                    "lon":                  osm_row["lon"],
                    "lat":                  osm_row["lat"],
                    "tier1":                osm_row["tier1"],
                    "tier2":                osm_row["tier2"],
                    "sources":              ["osm", "overture"],
                    "match_dist":           match_dist,
                    "match_score":          match_score,
                    "web_match":            web_match,
                    "phone_match":          phone_match,
                    "st_match":             st_match,
                    "house_match":          house_match,
                    "pc_match":             pc_match,
                    "wiki_match":           wiki_match,
                    "cuisine_match":        cuisine_match,
                    "website":              _best_attr(osm_row.get("website"),       best_match.get("website")),
                    "phone":                _best_attr(osm_row.get("phone"),         best_match.get("phone")),
                    "opening_hours":        _best_attr(osm_row.get("opening_hours"), best_match.get("opening_hours")),
                    "addr_street":          _best_attr(osm_row.get("addr_street"),   best_match.get("addr_street")),
                    "addr_house":           _best_attr(osm_row.get("addr_house"),    best_match.get("addr_house")),
                    "addr_postcode":        _best_attr(osm_row.get("addr_postcode"), best_match.get("addr_postcode")),
                    "cuisine":              _best_attr(osm_row.get("cuisine"),       best_match.get("cuisine")),
                    "geom_type":            osm_row.get("geom_type"),
                    "wikidata":             _best_attr(osm_row.get("wikidata"),      best_match.get("wikidata")),
                    "wikipedia":            osm_row.get("wikipedia"),
                    "brand":                osm_row.get("brand"),
                    "operator":             osm_row.get("operator"),
                    "social":               osm_row.get("social"),
                    "wheelchair":           osm_row.get("wheelchair"),
                    "osm_category":         osm_row.get("osm_category"),
                    "overture_category":    best_match.get("overture_category"),
                    "overture_categories":  best_match.get("overture_categories"),
                })
            else:
                # No match or Overture POI already taken
                merged_rows.append({
                    "id":                   _make_id(osm_row["osm_id"]),
                    "osm_id":               osm_row["osm_id"],
                    "overture_id":          None,
                    "name":                 osm_row["name"],
                    "lon":                  osm_row["lon"],
                    "lat":                  osm_row["lat"],
                    "tier1":                osm_row["tier1"],
                    "tier2":                osm_row["tier2"],
                    "sources":              ["osm"],
                    "website":              osm_row.get("website"),
                    "phone":                osm_row.get("phone"),
                    "opening_hours":        osm_row.get("opening_hours"),
                    "addr_street":          osm_row.get("addr_street"),
                    "addr_house":           osm_row.get("addr_house"),
                    "addr_postcode":        osm_row.get("addr_postcode"),
                    "cuisine":              osm_row.get("cuisine"),
                    "geom_type":            osm_row.get("geom_type"),
                    "wikidata":             osm_row.get("wikidata"),
                    "wikipedia":            osm_row.get("wikipedia"),
                    "brand":                osm_row.get("brand"),
                    "operator":             osm_row.get("operator"),
                    "social":               osm_row.get("social"),
                    "wheelchair":           osm_row.get("wheelchair"),
                    "osm_category":         osm_row.get("osm_category"),
                    "overture_category":    None,
                    "overture_categories":  None,
                })

    # Append unmatched Overture POIs
    for ov_row in ov_records:
        if ov_row["overture_id"] not in matched_overture_ids:
            merged_rows.append({
                "id":                   _make_id(ov_row["overture_id"]),
                "osm_id":               None,
                "overture_id":          ov_row["overture_id"],
                "name":                 ov_row["name"],
                "lon":                  ov_row["lon"],
                "lat":                  ov_row["lat"],
                "tier1":                ov_row["tier1"],
                "tier2":                ov_row["tier2"],
                "sources":              ["overture"],
                "website":              ov_row.get("website"),
                "phone":                ov_row.get("phone"),
                "opening_hours":        ov_row.get("opening_hours"),
                "addr_street":          ov_row.get("addr_street"),
                "addr_house":           ov_row.get("addr_house"),
                "addr_postcode":        ov_row.get("addr_postcode"),
                "cuisine":              ov_row.get("cuisine"),
                "wikidata":             ov_row.get("wikidata"),
                "osm_category":         None,
                "overture_category":    ov_row.get("overture_category"),
                "overture_categories":  ov_row.get("overture_categories"),
            })

    log.info(
        f"  Conflation complete: {len(merged_rows):,} total POIs "
        f"({len(matched_overture_ids):,} pairs merged)"
    )
    return pd.DataFrame(merged_rows)
