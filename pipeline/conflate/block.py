"""Assign H3 index (resolution 11) to every POI for spatial blocking."""

import h3
import pandas as pd


H3_RESOLUTION = 11  # ~24 m edge length


def assign_h3(df: pd.DataFrame) -> pd.DataFrame:
    """Add a 'h3_index' column to *df* (which must have 'lat' and 'lon')."""
    df = df.copy()
    df["h3_index"] = df.apply(
        lambda r: h3.latlng_to_cell(r["lat"], r["lon"], H3_RESOLUTION), axis=1
    )
    return df
