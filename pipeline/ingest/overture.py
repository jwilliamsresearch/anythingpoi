"""Fetch Overture Maps places via DuckDB + httpfs.

Schema detection
────────────────
Overture's Parquet schema has changed across releases:
  - geometry: WKB blob (older) → native GEOMETRY type (2025+)
  - categories: struct with primary+alternate → alternate-only list (2026+)

fetch_overture() probes the actual file schema and builds the correct query
automatically, so it works against any release without manual changes.
"""

import os
import logging
import pandas as pd
import duckdb

from pipeline.taxonomy.crosswalk import classify_overture

log = logging.getLogger(__name__)

BboxTuple = tuple[float, float, float, float]

OVERTURE_S3 = "s3://overturemaps-us-west-2/release/2026-04-15.0/theme=places/type=*/*"

# Ordered schema candidates — first one that works wins.
# 2026 schema confirmed: geometry=native GEOMETRY, categories.primary=string, categories.alternate=list
_SCHEMA_CANDIDATES = [
    # 2026: Quoted fields (primary is a reserved word in DuckDB)
    {
        "lon":          "ST_X(geometry)",
        "lat":          "ST_Y(geometry)",
        "category_main":'categories."primary"',
        "category_alt": "categories.alternate",
    },
    # 2025–2026: geometry is native GEOMETRY type, categories has primary + alternate
    {
        "lon":          "ST_X(geometry)",
        "lat":          "ST_Y(geometry)",
        "category_main":"categories.primary",
        "category_alt": "categories.alternate",
    },
    # 2026 alternate-only fallback (if primary field absent)
    {
        "lon":          "ST_X(geometry)",
        "lat":          "ST_Y(geometry)",
        "category_main":"categories.alternate[1]",
        "category_alt": "categories.alternate",
    },
]


def _build_query(schema: dict, s3_path: str, min_lon: float, min_lat: float,
                 max_lon: float, max_lat: float) -> str:
    return f"""
        SELECT
            id,
            COALESCE(names."primary", brand."names"."primary") AS name,
            COALESCE({schema['category_main']}, taxonomy."primary") AS category_main,
            COALESCE({schema['category_alt']}, taxonomy.alternates) AS category_alt,
            websites[1]                                  AS website,
            phones[1]                                    AS phone,
            CAST(NULL AS VARCHAR)                        AS opening_hours,
            addresses[1].freeform                        AS addr_street,
            CAST(NULL AS VARCHAR)                        AS addr_house,
            addresses[1].postcode                        AS addr_postcode,
            brand.wikidata                               AS wikidata,
            categories.alternate[2]                      AS cuisine,
            {schema['lon']}                              AS lon,
            {schema['lat']}                              AS lat
        FROM read_parquet('{s3_path}', hive_partitioning=1)
        WHERE bbox.xmin BETWEEN {min_lon} AND {max_lon}
          AND bbox.ymin BETWEEN {min_lat} AND {max_lat}
          AND COALESCE(names."primary", brand."names"."primary") IS NOT NULL
          AND operating_status != 'permanently_closed'
    """


def _normalize_categories(value) -> str | None:
    if value is None:
        return None
    if pd.api.types.is_list_like(value) and not isinstance(value, (str, bytes)):
        items = [
            str(x)
            for x in value
            if x is not None and not pd.isna(x) and str(x) != ""
        ]
        return ",".join(items) if items else None
    if pd.isna(value):
        return None
    text = str(value)
    return text if text else None


def fetch_overture(
    bbox: BboxTuple,
    region: str = None,
    s3_path: str = OVERTURE_S3,
) -> pd.DataFrame:
    """Query Overture S3 within *bbox* and return a normalised POI DataFrame.

    Args:
        bbox:     (min_lon, min_lat, max_lon, max_lat)
        s3_path:  Overture S3 release path.
    """
    min_lon, min_lat, max_lon, max_lat = bbox
    log.info(f"  Overture bbox: lon [{min_lon}, {max_lon}]  lat [{min_lat}, {max_lat}]")

    # Priority 1: Check for local offline parquet files (much faster)
    local_path = None
    if region:
        test_path = os.path.join("overture_offline", f"overture_{region}.parquet")
        if os.path.exists(test_path):
            local_path = test_path

    # If we found a local file, use it as the source
    if local_path:
        log.info(f"  Using local Overture data: {local_path}")
        s3_path = local_path

    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs;")
    con.execute("INSTALL spatial; LOAD spatial;")
    
    # Only set S3 keys if we are actually hitting S3
    if s3_path.startswith("s3://"):
        con.execute("SET s3_region='us-west-2';")
        con.execute("SET s3_access_key_id='';")
        con.execute("SET s3_secret_access_key='';")

    log.info("Running Overture DuckDB query...")
    df = None
    used_schema = None
    
    # If using local file, the query should be simplified to avoid s3-specific errors
    source_expr = f"read_parquet('{s3_path}')" if not s3_path.startswith("s3://") else f"read_parquet('{s3_path}', hive_partitioning=1)"
    
    for i, schema in enumerate(_SCHEMA_CANDIDATES):
        try:
            # Build query with the dynamic source expression
            query = f"""
                SELECT
                    id,
                    COALESCE(names."primary", brand."names"."primary") AS name,
                    COALESCE({schema['category_main']}, taxonomy."primary") AS category_main,
                    COALESCE({schema['category_alt']}, taxonomy.alternates) AS category_alt,
                    websites[1]                                  AS website,
                    phones[1]                                    AS phone,
                    CAST(NULL AS VARCHAR)                        AS opening_hours,
                    addresses[1].freeform                        AS addr_street,
                    CAST(NULL AS VARCHAR)                        AS addr_house,
                    addresses[1].postcode                        AS addr_postcode,
                    brand.wikidata                               AS wikidata,
                    categories.alternate[2]                      AS cuisine,
                    {schema['lon']}                              AS lon,
                    {schema['lat']}                              AS lat
                FROM {source_expr}
                WHERE bbox.xmin BETWEEN {min_lon} AND {max_lon}
                  AND bbox.ymin BETWEEN {min_lat} AND {max_lat}
                  AND COALESCE(names."primary", brand."names"."primary") IS NOT NULL
                  AND operating_status != 'permanently_closed'
            """
            df = con.execute(query).df()
            used_schema = i
            break
        except duckdb.Error as exc:
            log.debug(f"  Schema candidate {i} failed: {exc}")

    con.close()

    if df is None:
        raise RuntimeError(
            "All Overture schema candidates failed. "
            "Check the S3 path and update OVERTURE_S3 if the release has changed."
        )

    log.info(f"  Raw Overture rows: {len(df)}  (schema variant {used_schema})")

    if df.empty:
        log.warning(f"  Overture returned 0 rows for region: {region}")
        # Return empty DF with correct columns
        return pd.DataFrame(columns=["overture_id", "name", "lon", "lat", "tier1", "tier2", "source",
                                    "overture_category", "overture_categories",
                                    "website", "phone", "opening_hours", "wikidata",
                                    "addr_street", "addr_house", "addr_postcode", "cuisine"])

    tiers = df.apply(
        lambda r: classify_overture(r["category_main"], r["category_alt"]),
        axis=1,
        result_type="expand",
    )
    df["tier1"] = tiers[0]
    df["tier2"] = tiers[1]
    df["source"] = "overture"

    df = df.rename(columns={"id": "source_id"})
    df["overture_id"] = "overture_" + df["source_id"].astype(str)

    # Preserve raw Overture categories for enrichment
    df["overture_category"] = df["category_main"].astype(str).where(df["category_main"].notna(), None)
    df["overture_categories"] = df["category_alt"].apply(_normalize_categories)

    keep = ["overture_id", "name", "lon", "lat", "tier1", "tier2", "source",
            "overture_category", "overture_categories",
            "website", "phone", "opening_hours", "wikidata",
            "addr_street", "addr_house", "addr_postcode", "cuisine"]
    return df[keep].reset_index(drop=True)
